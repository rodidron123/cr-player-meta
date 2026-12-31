import assert from "node:assert/strict";
import fs from "node:fs/promises";
import vm from "node:vm";

const data = JSON.parse(await fs.readFile(new URL("../data/meta_decks.json", import.meta.url), "utf8"));
const html = await fs.readFile(new URL("../index.html", import.meta.url), "utf8");
const script = html.match(/<script>([\s\S]*?)<\/script>/)?.[1];
assert.ok(script, "Application script exists");
assert.ok(!/\b(?:gh[pousr]_[A-Za-z0-9_]{15,}|github_pat_[A-Za-z0-9_]{15,})\b/.test(html), "No literal GitHub token in application");

// Run the application with an in-memory DOM and mocked fetch; no live API requests or credentials.
const elements = new Map();
for (const id of ["metaInfo", "archetype", "decks", "search", "minLevel", "tag", "playerBox", "btnFind", "githubToken"]) {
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
assert.equal((elements.get("decks").innerHTML.match(/class="deck"/g) || []).length, data.decks.length);
assert.equal((elements.get("decks").innerHTML.match(/data-deck-link=/g) || []).length, data.decks.length);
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

// A player has English names in the API; matching uses stable card IDs instead.
const first = data.decks[0];
playerResponse = {
  tag: "#2PYLGQ",
  name: "<script>test</script>",
  trophies: 1234,
  cards: first.card_ids.map(id => ({
    id, name: "English API Name", level: 8, maxLevel: 8,
    evolutionLevel: first.hero_card_ids?.includes(id) ? 2 : 0
  }))
};
elements.get("tag").value = playerResponse.tag;
await run("refreshAll()");
assert.equal(run("PLAYER.cards.size"), 8);
assert.ok(elements.get("decks").innerHTML.includes('class="c ok"'));
assert.equal((elements.get("decks").innerHTML.match(/class="c ok"/g) || []).length, 8);
assert.ok(elements.get("playerBox").innerHTML.includes("&lt;script&gt;test&lt;/script&gt;"));
playerResponse.cards.forEach(card => { card.evolutionLevel = 0; });
await run("refreshAll()");
if (first.hero_card_ids?.length) {
  assert.ok(elements.get("decks").innerHTML.includes("Герой закрыт"));
  assert.ok(elements.get("decks").innerHTML.includes('class="c warn"'));
}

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
console.log("PASS: schema, all deck links, metadata rendering, malformed inputs, normalized levels, ID matching, locked hero, runtime token input, stale/malformed player data.");
