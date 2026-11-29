import { randomUUID } from "node:crypto";
import { existsSync, readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { createCloudBaseDatabase } from "./repository.mjs";
import { LOTTERY_TYPES, materializeV2Draw } from "./api-contract.mjs";
import { createApnsClient } from "./apns.mjs";
import { hasCompleteDrawNumbers } from "./normalize.mjs";

const configUrl = [
  new URL("../config/lotteries.json", import.meta.url),
  new URL("../../config/lotteries.json", import.meta.url),
].find((candidate) => existsSync(fileURLToPath(candidate)));
const lotteryNames = configUrl
  ? Object.fromEntries(Object.entries(JSON.parse(readFileSync(configUrl, "utf8")).lotteries)
    .map(([key, value]) => [key, value.name]))
  : {};

// APNs 整条通知上限 4096 字节，给 aps 和外壳留出余量。
const DRAW_PAYLOAD_LIMIT = 3400;
const CLAIM_BATCH_LIMIT = 500;
const MAX_DELIVERY_ATTEMPTS = 5;
const CLAIM_LEASE_MS = 3 * 60 * 1000;
const DRAW_COLUMNS = [
  "issue", "draw_date", "draw_time", "numbers", "prize_pool", "sales_amount",
  "prize_details", "source_fetched_at", "data_status",
].join(",");

function ensureSuccess(result, operation) {
  if (result?.error) {
    throw new Error(`${operation}: ${result.error.message ?? JSON.stringify(result.error)}`);
  }
  return result?.data ?? [];
}

export class ValidationError extends Error {}

function hasSubscribedLotteries(value) {
  if (Array.isArray(value)) return value.length > 0;
  if (typeof value === "string") {
    try {
      const parsed = JSON.parse(value);
      return Array.isArray(parsed) && parsed.length > 0;
    } catch {
      return false;
    }
  }
  return false;
}

const pad = (value) => String(value).padStart(2, "0");

/** 通知正文里的开奖号码。手机本机核对失败时，用户看到的就是这一行。 */
export function numbersText(lotteryType, numbers = {}) {
  const list = (value) => (Array.isArray(value) ? value : value == null ? [] : [value]);
  if (lotteryType === "ssq") return `${list(numbers.red).map(pad).join(" ")} + ${list(numbers.blue).map(pad).join(" ")}`;
  if (lotteryType === "dlt") return `${list(numbers.front).map(pad).join(" ")} + ${list(numbers.back).map(pad).join(" ")}`;
  if (lotteryType === "qlc") return `${list(numbers.basic).map(pad).join(" ")} + ${list(numbers.special).map(pad).join(" ")}`;
  if (lotteryType === "kl8") return list(numbers.nums).map(pad).join(" ");
  if (lotteryType === "qxc") {
    const digits = list(numbers.digits);
    return `${digits.slice(0, 6).join(" ")} + ${digits.slice(6).join(" ")}`;
  }
  return list(numbers.digits).join(" ");
}

/**
 * 随通知带下去的开奖数据，和 /v2/draws 里的单条开奖同一个结构，App 用同一套解码。
 * 奖级只留名称和金额；还是放不下（快乐8 的奖级表最长）就整个不带 ——
 * 手机那边会把中奖的票显示成「奖金待公布」，打开 App 后照常补上。
 */
export function drawPayload(lotteryType, drawRow) {
  const full = materializeV2Draw(drawRow);
  const slim = {
    issue: full.issue,
    date: full.date,
    numbers: full.numbers,
    prizes: (full.prizes ?? [])
      .filter((item) => item.name && item.amount)
      .map((item) => ({
        name: item.name,
        amount: item.amount,
        ...(item.extra_amount ? { extra_amount: item.extra_amount } : {}),
      })),
  };
  if (!slim.prizes.length) delete slim.prizes;
  const fits = (value) => Buffer.byteLength(JSON.stringify(value)) <= DRAW_PAYLOAD_LIMIT;
  if (!fits(slim)) delete slim.prizes;
  return { lottery_type: lotteryType, draw: slim };
}

export class DrawPushStore {
  constructor(database = createCloudBaseDatabase()) {
    this.db = database;
  }

  /** 设备只登记通知开关和客户端能力。 */
  async registerDevice({ token, environment, bundle_id: bundleId, enabled, lotteries, passive_draws: passiveDraws = false }) {
    const normalized = String(token ?? "").trim().toLowerCase();
    if (!/^[0-9a-f]{64,200}$/.test(normalized)) throw new ValidationError("invalid_token");
    if (enabled !== undefined && typeof enabled !== "boolean") throw new ValidationError("invalid_enabled");
    if (typeof passiveDraws !== "boolean") throw new ValidationError("invalid_passive_draws");
    if (enabled === undefined &&
        (!Array.isArray(lotteries) || lotteries.some((item) => !LOTTERY_TYPES.includes(item)))) {
      throw new ValidationError("invalid_lotteries");
    }
    const subscribed = enabled ?? (lotteries.length > 0);
    ensureSuccess(
      await this.db.from("push_devices").upsert({
        token: normalized,
        environment: environment === "sandbox" ? "sandbox" : "production",
        bundle_id: String(bundleId ?? "").slice(0, 200),
        passive_draws: passiveDraws,
        lotteries: subscribed ? [...LOTTERY_TYPES].sort() : [],
        disabled: false,
        last_error: null,
        updated_at: new Date().toISOString(),
      }, { onConflict: "token" }),
      "register push device",
    );
    return { ok: true };
  }

  async disableDevice(token, reason) {
    ensureSuccess(
      await this.db.from("push_devices")
        .update({ disabled: true, last_error: String(reason).slice(0, 200), updated_at: new Date().toISOString() })
        .eq("token", token),
      "disable push device",
    );
  }

  async drawRow(lotteryType, issue) {
    const rows = ensureSuccess(
      await this.db.from("lottery_draws").select(DRAW_COLUMNS)
        .eq("lottery_type", lotteryType).eq("issue", issue).limit(1),
      "read draw for push",
    );
    return rows[0] ?? null;
  }

  /**
   * 认领本期尚未被 APNs 接受的设备。
   *
   * 注意：`@cloudbase/node-sdk` 的 `app.rdb()` 只提供 `from(table)` 表操作，没有 `.rpc()` 方法；
   * 这里直接用 `draw_push_deliveries` 上的 `ignoreDuplicates` / `attempts` 乐观锁实现并发安全认领，
   * 写完再读回 `claim_id` 确认归属，不依赖复合主键的 RETURNING 行为。
   */
  async claim(lotteryType, issue, claimId, now = Date.now()) {
    this.lastClaimSummary = null;
    const legacy = ensureSuccess(
      await this.db.from("draw_push_log")
        .select("delivered")
        .eq("lottery_type", lotteryType)
        .eq("issue", issue)
        .gt("delivered", 0)
        .limit(1),
      "read legacy draw push log",
    );
    if (legacy.length) {
      this.lastClaimSummary = { reason: "legacy_logged" };
      return [];
    }

    const allDevices = ensureSuccess(
      await this.db.from("push_devices")
        .select("token,environment,passive_draws,lotteries,disabled")
        .order("token", { ascending: true }),
      "list push devices",
    );
    let disabledDevices = 0;
    let unsubscribedDevices = 0;
    const activeDevices = [];
    for (const row of allDevices) {
      if (row.disabled) {
        disabledDevices += 1;
        continue;
      }
      if (!hasSubscribedLotteries(row.lotteries)) {
        unsubscribedDevices += 1;
        continue;
      }
      activeDevices.push(row);
    }
    if (!activeDevices.length) {
      this.lastClaimSummary = {
        reason: "no_active_devices",
        total_devices: allDevices.length,
        disabled_devices: disabledDevices,
        unsubscribed_devices: unsubscribedDevices,
      };
      return [];
    }

    const existingRows = ensureSuccess(
      await this.db.from("draw_push_deliveries")
        .select("device_token,attempts,accepted_at,lease_until,last_error")
        .eq("lottery_type", lotteryType)
        .eq("issue", issue),
      "read draw push deliveries",
    );
    const byToken = new Map(existingRows.map((row) => [row.device_token, row]));

    let acceptedDeliveries = 0;
    let leasedDeliveries = 0;
    let exhaustedDeliveries = 0;
    let inactiveDeliveries = 0;
    const candidates = [];
    for (const device of activeDevices) {
      const existing = byToken.get(device.token);
      if (existing) {
        if (existing.accepted_at != null) { acceptedDeliveries += 1; continue; }
        if ((existing.attempts ?? 0) >= MAX_DELIVERY_ATTEMPTS) { exhaustedDeliveries += 1; continue; }
        if ((existing.last_error ?? "") === "inactive_device") { inactiveDeliveries += 1; continue; }
        const leaseMs = existing.lease_until ? Date.parse(existing.lease_until) : Number.NEGATIVE_INFINITY;
        if (Number.isFinite(leaseMs) && leaseMs > now) { leasedDeliveries += 1; continue; }
      }
      candidates.push({ device, existing, attempts: existing?.attempts ?? 0 });
    }
    if (!candidates.length) {
      this.lastClaimSummary = {
        reason: "all_settled_or_cooldown",
        active_devices: activeDevices.length,
        accepted_deliveries: acceptedDeliveries,
        leased_deliveries: leasedDeliveries,
        exhausted_deliveries: exhaustedDeliveries,
        inactive_deliveries: inactiveDeliveries,
      };
      return [];
    }
    candidates.sort((a, b) => (a.attempts - b.attempts) || (a.device.token < b.device.token ? -1 : a.device.token > b.device.token ? 1 : 0));

    const leaseUntil = new Date(now + CLAIM_LEASE_MS).toISOString();
    const claimed = [];
    for (const { device, existing } of candidates.slice(0, CLAIM_BATCH_LIMIT)) {
      if (!existing) {
        ensureSuccess(
          await this.db.from("draw_push_deliveries").upsert({
            lottery_type: lotteryType,
            issue,
            device_token: device.token,
            claim_id: claimId,
            lease_until: leaseUntil,
            attempts: 1,
          }, { onConflict: "lottery_type,issue,device_token", ignoreDuplicates: true }),
          "claim new draw push delivery",
        );
      } else {
        const previousAttempts = existing.attempts ?? 0;
        ensureSuccess(
          await this.db.from("draw_push_deliveries")
            .update({
              claim_id: claimId,
              lease_until: leaseUntil,
              attempts: previousAttempts + 1,
            })
            .eq("lottery_type", lotteryType)
            .eq("issue", issue)
            .eq("device_token", device.token)
            .eq("attempts", previousAttempts)
            .is("accepted_at", null),
          "claim retry draw push delivery",
        );
      }

      const [verified] = ensureSuccess(
        await this.db.from("draw_push_deliveries")
          .select("claim_id,accepted_at")
          .eq("lottery_type", lotteryType)
          .eq("issue", issue)
          .eq("device_token", device.token)
          .limit(1),
        "verify claimed draw push delivery",
      );
      if (verified?.claim_id === claimId && !verified.accepted_at) {
        claimed.push({
          token: device.token,
          environment: device.environment,
          passiveDraws: device.passive_draws === true,
        });
      }
    }
    if (!claimed.length) {
      this.lastClaimSummary = {
        reason: "claim_conflict",
        active_devices: activeDevices.length,
        candidates: candidates.length,
      };
    }
    return claimed;
  }

  async recordDelivery(lotteryType, issue, claimId, result) {
    const error = result.gone ? "inactive_device" : (result.reason || `http_${result.status}`);
    ensureSuccess(
      await this.db.from("draw_push_deliveries")
        .update({
          accepted_at: result.ok ? new Date().toISOString() : null,
          // Leave failed claims on cooldown before the next scheduled attempt.
          ...(result.ok || result.gone ? { lease_until: null } : {}),
          last_error: result.ok ? null : error,
        })
        .eq("lottery_type", lotteryType).eq("issue", issue)
        .eq("device_token", result.token).eq("claim_id", claimId),
      "record draw push delivery",
    );
  }

}

/** Push an alert after the numbers are available. APNs acceptance is recorded per device. */
export async function pushDraw({
  lotteryType,
  issue,
  store = new DrawPushStore(),
  apns = createApnsClient(),
}) {
  if (!apns) return { push: "not_configured" };
  const draw = await store.drawRow(lotteryType, issue);
  if (!hasCompleteDrawNumbers(lotteryType, draw?.numbers ?? {})) return { push: "no_numbers" };

  const claimId = randomUUID();
  const devices = await store.claim(lotteryType, issue, claimId);
  if (!devices.length) {
    return {
      push: "no_pending_devices",
      ...(store.lastClaimSummary ? { detail: store.lastClaimSummary } : {}),
    };
  }

  const name = lotteryNames[lotteryType] ?? lotteryType;
  const results = await apns.send(devices, {
    title: `${name} ${issue} 期开奖`,
    body: numbersText(lotteryType, draw.numbers),
    threadId: `draw-${lotteryType}`,
    contentAvailable: true,
    mutableContent: true,
    collapseId: `draw-${lotteryType}-${issue}`,
    data: drawPayload(lotteryType, draw),
  });

  let recordFailures = 0;
  for (let offset = 0; offset < results.length; offset += 25) {
    const recorded = await Promise.allSettled(results.slice(offset, offset + 25).map(async (result) => {
      await store.recordDelivery(lotteryType, issue, claimId, result);
      if (result.gone) await store.disableDevice(result.token, result.reason || `http_${result.status}`);
    }));
    recordFailures += recorded.filter((item) => item.status === "rejected").length;
  }
  const accepted = results.filter((item) => item.ok).length;
  const errors = Object.create(null);
  for (const result of results.filter((item) => !item.ok)) {
    const reason = result.reason || `http_${result.status}`;
    errors[reason] = (errors[reason] ?? 0) + 1;
  }
  return {
    push: accepted === devices.length ? "accepted" : (accepted ? "partial_failure" : "failed"),
    devices: devices.length,
    accepted,
    ...(accepted < devices.length ? { push_errors: errors } : {}),
    ...(recordFailures ? { record_failures: recordFailures } : {}),
  };
}
