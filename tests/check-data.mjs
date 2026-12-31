import assert from "node:assert/strict";
import fs from "node:fs/promises";
import vm from "node:vm";

const data = JSON.parse(await fs.readFile(process.env.META_TEST_FILE || new URL("../data/meta_decks.json", import.meta.url), "utf8"));
const html = await fs.readFile(new URL("../index.html", import.meta.url), "utf8");
const script = html.match(/<script>([\s\S]*?)<\/script>/)?.[1];
assert.ok(script, "Application script exists");
assert.ok(!/\b(?:gh[pousr]_[A-Za-z0-9_]{15,}|github_pat_[A-Za-z0-9_]{15,})\b/.test(html), "No literal GitHub token in application");

// Run the application with an in-memory DOM and mocked fetch; no live API requests or credentials.
const elements = new Map();
for (const id of ["metaInfo", "metaStatus", "archetype", "decks", "search", "minLevel", "tag", "playerBox", "btnFind", "btnMeta", "githubToken", "fitFilter", "sortMode", "resultTitle", "moreDecks"]) {
  elements.set(id, {
    value: id === "minLevel" ? "16" : "",
    innerHTML: "",
    textContent: "",
    style: {},
    focus() {},
    addEventListener() {},
    insertAdjacentHTML(_position, fragment) { this.innerHTML += fragment; }
  });
}
let metaResponse = data;
let playerResponse = null;
let dispatch = null;
const alerts = [];
const context = vm.createContext({
  console: {error() {}, log() {}},
  URL,
  document: {getElementById: id => elements.get(id)},
  alert: message => alerts.push(message),
  navigator: {clipboard: {writeText: async () => {}}},
  fetch: async (url, options) => {
    if(url.endsWith("/dispatches")){
      dispatch = options;
      return {ok:true};
    }
    return {
      ok: url.includes("meta_decks.json") || !!playerResponse,
      json: async () => url.includes("meta_decks.json") ? metaResponse : playerResponse
    };
  },
  meta: data
});
// Exercise the source exactly as committed, with only external services mocked.
vm.runInContext(script, context);
const run = expression => vm.runInContext(expression, context);

// Ensure all metadata loads and invalid records are rejected.
await run("loadMeta()");
assert.equal(run("META.length"), data.decks.length);
assert.equal((elements.get("decks").innerHTML.match(/class="deck"/g) || []).length, Math.min(24,data.decks.length));
assert.equal((elements.get("decks").innerHTML.match(/data-deck-link=/g) || []).length, Math.min(24,data.decks.length));
for (const mutate of [
  d => { d.decks[0].cards.pop(); },
  d => { d.decks[0].card_ids[1] = d.decks[0].card_ids[0]; },
  d => { d.decks[0].deckLink = "https://example.com/"; },
  d => { d.decks[0].deckLink = "https://link.clashroyale.com/deck/ru?deck=123"; },
  d => { d.decks[0].winrate = 101; },
  d => { d.decks[0].hero_card_ids = [999]; }
]) {
  const invalid = structuredClone(data);
  mutate(invalid);
  context.bad = invalid;
  assert.throws(() => run("validateMeta(bad)"));
}

// Check level normalization across all rarities and invalid data.
for (const max of [16, 14, 11, 8, 6]) {
  assert.equal(run(`normalizeCardLevel({level:${max}, maxLevel:${max}})`), 16);
  assert.equal(run(`normalizeCardLevel({level:${max}-1, maxLevel:${max}})`), 15);
}
assert.equal(run("normalizeCardLevel({level:17,maxLevel:16})"), 0);
assert.equal(run("normalizeTag(' #2pylgq ')"), "#2PYLGQ");
assert.equal(run("normalizeTag('bad tag')"), null);
elements.get("tag").value = "#2PYLGQ";
await run("applyPlayer()");
assert.ok(alerts.at(-1).includes("GitHub PAT"));
assert.equal(dispatch, null);
elements.get("githubToken").value = "test-credential";
await run("applyPlayer()");
assert.equal(dispatch.headers.Authorization, "Bearer test-credential");
assert.equal(JSON.parse(dispatch.body).client_payload.tag, "#2PYLGQ");
const requestId = JSON.parse(dispatch.body).client_payload.request_id;
assert.match(requestId,/^[a-z0-9-]{1,64}$/);

// Two explicit special forms and a single deck make compatibility tests independent of the live sample.
const first = structuredClone(data.decks[0]);
first.hero_card_ids = [first.card_ids[0]];
first.evolution_card_ids = [first.card_ids[1]];
const fixture = {season:"test",updated_at:"2026-12-31T12:00:00Z",decks:[first]};
metaResponse = fixture;
context.first = first;
playerResponse = {
  tag: "#2PYLGQ",
  name: "<script>test</script>",
  trophies: 1234,
  cards: first.card_ids.map(id => ({
    id, name: "English API Name", level: 8, maxLevel: 8,
    evolutionLevel: first.hero_card_ids.includes(id) ? 2 : first.evolution_card_ids.includes(id) ? 1 : 0
  }))
};
elements.get("tag").value = playerResponse.tag;
await run("refreshAll()");
assert.equal(run("PLAYER"), null);
assert.ok(elements.get("playerBox").textContent.includes("Свежий профиль ещё не готов"));
playerResponse._fetch = {request_id:requestId,updated_at:"2026-12-31T12:00:00Z"};
await run("refreshAll()");
assert.equal(run("PLAYER.cards.size"), 8);
assert.ok(elements.get("decks").innerHTML.includes('class="c ok has-level"'));
assert.equal((elements.get("decks").innerHTML.match(/class="c ok has-level"/g) || []).length, 8);
assert.ok(elements.get("decks").innerHTML.includes("Готова к игре"));
assert.ok(elements.get("playerBox").innerHTML.includes("&lt;script&gt;test&lt;/script&gt;"));
assert.equal(run("evaluateDeck(first,PLAYER,16).ready"), true);

playerResponse.cards.forEach(card => { card.evolutionLevel = 0; });
await run("refreshAll()");
assert.ok(elements.get("decks").innerHTML.includes("Герой закрыт"));
assert.ok(elements.get("decks").innerHTML.includes("Эво закрыта"));
assert.equal(run("evaluateDeck(first,PLAYER,16).missingForms"), 2);
assert.equal(run("evaluateDeck(first,PLAYER,16).available"), false);
elements.get("fitFilter").value = "ready";
run("renderDecks()");
assert.ok(elements.get("decks").innerHTML.includes("Нет колод"));
elements.get("fitFilter").value = "all";

playerResponse.cards[0].level = 7; // actual level 15
playerResponse.cards[0].evolutionLevel = 2;
playerResponse.cards[1].evolutionLevel = 1;
await run("refreshAll()");
assert.equal(run("evaluateDeck(first,PLAYER,16).levelDeficit"), 1);
assert.equal(run("evaluateDeck(first,PLAYER,16).available"), true);
assert.equal(run("evaluateDeck(first,PLAYER,16).ready"), false);
elements.get("minLevel").value = "";
assert.equal(run("targetLevel()"), 15);
assert.equal(run("evaluateDeck(first,PLAYER,targetLevel()).ready"), true);
const missing = playerResponse.cards.pop();
await run("refreshAll()");
assert.equal(run("evaluateDeck(first,PLAYER,16).bad"), 1);
assert.equal(run("evaluateDeck(first,PLAYER,16).available"), false);
playerResponse.cards.push(missing);

// Real meta uses a conservative score and explicit observed win/loss/draw counts.
context.live = {source:"official_ranked_battlelogs", season:"2026-12",updated_at:"2026-12-31T12:00:00Z",
  sample:{mode:"ranked",window_hours:72,players_requested:10,players_fetched:10,battle_count:35,observations:70,unique_variants:1},
  decks:[{...first,games:10,wins:6,losses:3,draws:1,winrate:60,meta_score:31,avg_elixir:null}]
};
assert.doesNotThrow(() => run("validateMeta(live)"));
assert.throws(() => run("validateMeta({...live,decks:[{...live.decks[0],wins:9}]})"));
assert.throws(() => run("validateMeta({...live,decks:[live.decks[0],live.decks[0]],sample:{...live.sample,unique_variants:2}})"));
assert.equal(run('rankDecks([{games:1,winrate:100,meta_score:20.6},{games:100,winrate:55,meta_score:45.2}],"reliable",null)[0].games'),100);
const responseBefore = dispatch;
await run("requestMeta()");
assert.notEqual(dispatch,responseBefore);
assert.equal(JSON.parse(dispatch.body).event_type,"fetch-meta");
context.location = {protocol:"https:",hostname:"rodidron123.github.io"};
assert.ok(run('dataUrl("meta_decks.json")').startsWith("https://raw.githubusercontent.com/rodidron123/cr-player-meta/main/data/meta_decks.json?ts="));
delete context.location;
// Ignore a different player's cached JSON, including when a request fails.
playerResponse.tag = "#2PYLGR";
await run("refreshAll()");
assert.equal(run("PLAYER"), null);
assert.ok(elements.get("playerBox").textContent.includes("#2PYLGQ"));
playerResponse = {reason: "notFound"};
await run("refreshAll()");
assert.equal(run("PLAYER"), null);
assert.ok(elements.get("playerBox").textContent.includes("Некорректный JSON"));

// Invalid metadata clears stale results and does not crash the page.
metaResponse = {decks: {}};
await run("loadMeta()");
assert.equal(run("META.length"), 0);
assert.ok(elements.get("metaInfo").textContent.includes("Не удалось загрузить"));
console.log("PASS: metadata schema and pagination, reliability ranking, ID/level matching, evolution/hero locks, fit filters, automatic level, API dispatches, stale/malformed data.");
