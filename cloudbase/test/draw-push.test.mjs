import test from "node:test";
import assert from "node:assert/strict";
import { DrawPushStore, drawPayload, numbersText, pushDraw } from "../src/draw-push.mjs";
import { handleHttp } from "../src/api-handler.mjs";
import { createCloudBaseDatabase } from "../src/repository.mjs";
import { createFakeDb } from "./fake-db.mjs";
import { LOTTERY_TYPES } from "../src/api-contract.mjs";
import { authenticatedEvent, testAccess } from "./access-fixture.mjs";

const TOKEN_A = "aa".repeat(32);
const TOKEN_B = "bb".repeat(32);
const ssqRow = {
  lottery_type: "ssq",
  issue: "2026130",
  draw_date: "2026-11-10",
  numbers: { red: [5, 6, 10, 25, 27, 30], blue: [11] },
  prize_details: [
    { prize_name: "一等奖", require: "中6+1", winning_count: 4, prize_amount: "10000000" },
    { prize_name: "六等奖", require: "中0+1", winning_count: 900000, prize_amount: "5" },
  ],
};

function fakeApns() {
  const sent = [];
  return {
    sent,
    send: async (devices, message) => {
      sent.push({ tokens: devices.map((d) => d.token), message });
      return devices.map((d) => ({ token: d.token, ok: d.token !== TOKEN_B, gone: d.token === TOKEN_B, reason: d.token === TOKEN_B ? "Unregistered" : "" }));
    },
  };
}

const register = (db, body, headers) => handleHttp(
  authenticatedEvent({ httpMethod: "POST", path: "/lottery/v2/devices", body: JSON.stringify(body), ...(headers ? { headers } : {}) }),
  null, testAccess, new DrawPushStore(db),
);

test("登记设备：要读取密钥，校验令牌和彩种，重复登记是覆盖", async () => {
  const db = createFakeDb();
  const noKey = await handleHttp({ httpMethod: "POST", path: "/v2/devices", body: "{}" }, null, testAccess, new DrawPushStore(db));
  assert.equal(noKey.statusCode, 401);
  assert.equal((await register(db, { token: "short", lotteries: [] })).statusCode, 400);
  assert.equal((await register(db, { token: TOKEN_A, lotteries: ["sports"] })).statusCode, 400);
  assert.equal((await register(db, { token: TOKEN_A })).statusCode, 400);
  assert.equal(db.tables.push_devices?.length ?? 0, 0);

  const ok = await register(db, { token: TOKEN_A.toUpperCase(), environment: "sandbox", bundle_id: "app", lotteries: ["ssq", "dlt", "ssq"] });
  assert.equal(ok.statusCode, 200);
  assert.equal(ok.headers["cache-control"], "no-store");
  assert.deepEqual(db.tables.push_devices.map((d) => [d.token, d.environment, d.lotteries]), [[TOKEN_A, "sandbox", [...LOTTERY_TYPES].sort()]]);
  assert.equal(db.tables.push_devices[0].passive_draws, false);
  assert.equal((await register(db, { token: TOKEN_A, enabled: true, passive_draws: "true" })).statusCode, 400);
  assert.equal((await register(db, { token: TOKEN_A, enabled: true, passive_draws: true })).statusCode, 200);
  assert.equal(db.tables.push_devices[0].passive_draws, true);
  assert.equal((await register(db, { token: TOKEN_A, enabled: true })).statusCode, 200);
  assert.equal(db.tables.push_devices[0].passive_draws, false);
  assert.deepEqual(db.tables.push_devices[0].lotteries, [...LOTTERY_TYPES].sort());
  assert.equal((await register(db, { token: TOKEN_A, enabled: "false" })).statusCode, 400);
  await register(db, { token: TOKEN_A, enabled: false });
  assert.deepEqual(db.tables.push_devices.map((d) => [d.environment, d.lotteries]), [["production", []]]);
  // 其它写方法仍然不允许
  const put = await handleHttp(authenticatedEvent({ httpMethod: "PUT", path: "/v2/devices" }), null, testAccess);
  assert.equal(put.statusCode, 405);
});

test("通知正文是开奖号码，各彩种的写法", () => {
  assert.equal(numbersText("ssq", ssqRow.numbers), "05 06 10 25 27 30 + 11");
  assert.equal(numbersText("dlt", { front: [3, 13, 20, 25, 34], back: [9, 12] }), "03 13 20 25 34 + 09 12");
  assert.equal(numbersText("qlc", { basic: [7, 11, 15, 18, 25, 27, 30], special: 6 }), "07 11 15 18 25 27 30 + 06");
  assert.equal(numbersText("qxc", { digits: [9, 3, 8, 6, 2, 5, 12] }), "9 3 8 6 2 5 + 12");
  assert.equal(numbersText("pl3", { digits: [1, 7, 0] }), "1 7 0");
  assert.equal(numbersText("kl8", { nums: [1, 7, 80] }), "01 07 80");
});

test("随通知下发的开奖数据：只留核对要用的字段，放不下就不带奖级", () => {
  assert.deepEqual(drawPayload("ssq", ssqRow), {
    lottery_type: "ssq",
    draw: {
      issue: "2026130",
      date: "2026-11-10",
      numbers: ssqRow.numbers,
      prizes: [{ name: "一等奖", amount: "10000000" }, { name: "六等奖", amount: "5" }],
    },
  });
  const noPrizes = drawPayload("ssq", { ...ssqRow, prize_details: [] });
  assert.equal("prizes" in noPrizes.draw, false);
  const huge = { ...ssqRow, prize_details: Array.from({ length: 300 }, (_, i) => ({ prize_name: `选十中${i}的很长的奖级名字`, prize_amount: "5" })) };
  const trimmed = drawPayload("kl8", huge);
  assert.equal("prizes" in trimmed.draw, false);
  assert.ok(Buffer.byteLength(JSON.stringify(trimmed)) < 3600);
});

test("APNs failures are retried after lease expiry without resending to accepted or expired devices", async () => {
  const db = createFakeDb({ lottery_draws: [ssqRow], draw_push_deliveries: [], draw_push_log: [] });
  const store = new DrawPushStore(db);
  const tokenC = "cc".repeat(32);
  await store.registerDevice({ token: TOKEN_A, enabled: true, passive_draws: true });
  await store.registerDevice({ token: TOKEN_B, enabled: true });
  await store.registerDevice({ token: tokenC, enabled: true, passive_draws: true });
  const sent = [];
  const sentDevices = [];
  const apns = {
    send: async (devices, message) => {
      sent.push(devices.map((d) => d.token));
      sentDevices.push(devices);
      assert.equal(message.contentAvailable, true);
      assert.equal(message.mutableContent, true);
      assert.equal(message.collapseId, "draw-ssq-2026130");
      return devices.map(({ token }) => ({
        token, ok: token === TOKEN_A || sent.length > 1,
        status: token === TOKEN_B ? 410 : 503, gone: token === TOKEN_B,
        reason: token === TOKEN_B ? "Unregistered" : "ServiceUnavailable",
      }));
    },
  };
  const first = await pushDraw({ lotteryType: "ssq", issue: "2026130", store, apns });
  assert.deepEqual([first.push, first.accepted], ["partial_failure", 1]);
  assert.equal(first.push_errors.ServiceUnavailable, 1);
  assert.equal(sentDevices[0].find((d) => d.token === TOKEN_A).passiveDraws, true);
  assert.equal(sentDevices[0].find((d) => d.token === TOKEN_B).passiveDraws, false);
  assert.equal(db.tables.push_devices.find((d) => d.token === TOKEN_B).disabled, true);
  assert.equal(db.tables.draw_push_deliveries.find((d) => d.device_token === tokenC).accepted_at, null);

  // 冷却租约尚未过期前不会立刻重推
  const duringCooldown = await pushDraw({ lotteryType: "ssq", issue: "2026130", store, apns });
  assert.equal(duringCooldown.push, "no_pending_devices");
  assert.equal(duringCooldown.detail.reason, "all_settled_or_cooldown");
  assert.equal(duringCooldown.detail.leased_deliveries, 1);

  // 租约过期后只重推上次短暂失败的 tokenC，已接受的 TOKEN_A 和已失效的 TOKEN_B 不再认领
  db.tables.draw_push_deliveries.find((d) => d.device_token === tokenC).lease_until = "2020-01-01T00:00:00.000Z";
  const retry = await pushDraw({ lotteryType: "ssq", issue: "2026130", store, apns });
  assert.deepEqual([retry.push, retry.accepted], ["accepted", 1]);
  assert.deepEqual(sent, [[TOKEN_A, TOKEN_B, tokenC], [tokenC]]);
  assert.equal(db.tables.draw_push_deliveries.find((d) => d.device_token === tokenC).attempts, 2);

  // 全部接受后再次运行不重推
  const done = await pushDraw({ lotteryType: "ssq", issue: "2026130", store, apns });
  assert.equal(done.push, "no_pending_devices");
  assert.equal(done.detail.accepted_deliveries, 2);
});

test("legacy delivered log, max attempts, and disabled/unsubscribed devices are skipped", async () => {
  const db = createFakeDb({
    lottery_draws: [ssqRow],
    draw_push_log: [{ lottery_type: "ssq", issue: "2026130", delivered: 1 }],
  });
  const store = new DrawPushStore(db);
  await store.registerDevice({ token: TOKEN_A, enabled: true });
  assert.deepEqual(await store.claim("ssq", "2026130", "claim-1"), []);

  // 移除旧日志后，验证 5 次重试上限与退订设备过滤
  db.tables.draw_push_log = [];
  await store.registerDevice({ token: TOKEN_B, enabled: false });
  db.tables.draw_push_deliveries = [{
    lottery_type: "ssq",
    issue: "2026130",
    device_token: TOKEN_A,
    attempts: 5,
    accepted_at: null,
    lease_until: "2020-01-01T00:00:00.000Z",
    last_error: "ServiceUnavailable",
  }];
  assert.deepEqual(await store.claim("ssq", "2026130", "claim-2"), []);
});

test("real @cloudbase/node-sdk rdb client has no rpc method and claim uses only supported from() queries", async () => {
  const realDb = createCloudBaseDatabase("test-env", "test-key");
  assert.equal(typeof realDb.rpc, "undefined");
  assert.equal(typeof realDb.from, "function");

  const requests = [];
  realDb.fetch = async (url, options = {}) => {
    requests.push({ url: String(url), method: options.method ?? "GET" });
    if (String(url).includes("/draw_push_log")) {
      return new Response("[]", { status: 200, headers: { "content-type": "application/json" } });
    }
    if (String(url).includes("/push_devices")) {
      return new Response(JSON.stringify([{
        token: TOKEN_A, environment: "production", passive_draws: true, lotteries: ["ssq"],
      }]), { status: 200, headers: { "content-type": "application/json" } });
    }
    if (String(url).includes("/draw_push_deliveries") && (options.method ?? "GET") === "GET") {
      const body = String(url).includes("claim_id")
        ? [{ claim_id: "claim-real-1", accepted_at: null }]
        : [];
      return new Response(JSON.stringify(body), { status: 200, headers: { "content-type": "application/json" } });
    }
    return new Response("[]", { status: 201, headers: { "content-type": "application/json" } });
  };
  const store = new DrawPushStore(realDb);
  const claimed = await store.claim("ssq", "2026130", "claim-real-1");
  assert.deepEqual(claimed, [{ token: TOKEN_A, environment: "production", passiveDraws: true }]);
  assert.ok(requests.every((item) => !item.url.includes("/rpc/")));
});

test("missing configuration, missing numbers, and an empty claim are distinct", async () => {
  const db = createFakeDb({ lottery_draws: [ssqRow] });
  const store = new DrawPushStore(db);
  const apns = fakeApns();
  assert.deepEqual(await pushDraw({ lotteryType: "ssq", issue: "2026130", store, apns: null }), { push: "not_configured" });
  const empty = await pushDraw({ lotteryType: "ssq", issue: "2026130", store, apns });
  assert.equal(empty.push, "no_pending_devices");
  assert.equal(empty.detail.reason, "no_active_devices");
  assert.deepEqual(await pushDraw({ lotteryType: "ssq", issue: "2099001", store, apns }), { push: "no_numbers" });
  assert.deepEqual(apns.sent, []);
});

test("a partially collected issue never consumes its notification claim", async () => {
  const db = createFakeDb({ lottery_draws: [{ ...ssqRow, numbers: { red: [1, 2, 3, 4, 5, 6] } }] });
  const store = new DrawPushStore(db);
  await store.registerDevice({ token: TOKEN_A, enabled: true });
  assert.deepEqual(await pushDraw({ lotteryType: "ssq", issue: ssqRow.issue, store, apns: fakeApns() }),
    { push: "no_numbers" });
  assert.equal(db.tables.draw_push_deliveries?.length ?? 0, 0);
});
