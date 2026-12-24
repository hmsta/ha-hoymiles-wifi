// Run with node --test tests/grid_profile_card.test.cjs
const assert = require("node:assert/strict");
const test = require("node:test");
global.HTMLElement = class { attachShadow() {} };
global.customElements = new Map();
customElements.define = customElements.set;
global.window = {};
require("../custom_components/hoymiles_wifi/frontend/hoymiles-table-cards.js");

const Card = customElements.get("hoymiles-inverter-card");
const entity = "sensor.inverter_1421a000abcd_grid_profile";

function makeCard(config = {}) {
  const card = new Card();
  card.setConfig(config);
  card._hass = {states: {
    [entity]: {state: "2816 (2.0.2)"},
    "sensor.inverter_1421a000bbcd_grid_profile": {state: "2816 (2.0.0)"},
    "sensor.inverter_1421a000cbcd_grid_profile": {state: "unknown"},
  }};
  return card;
}

test("grid profile is a sortable default inverter column with no filter", () => {
  const card = makeCard();
  assert.ok(card._config.columns.includes("grid_profile"));
  assert.ok(!("grid_profile" in card._config.defaultFilters));
  const rows = card._rows();
  assert.deepEqual(rows.map(r => r.cells.grid_profile), ["2816 (2.0.2)", "2816 (2.0.0)", "—"]);
  card._sort = {key: "grid_profile", dir: "asc"};
  assert.equal(card._sortedRows(rows.slice(0,2))[0].cells.grid_profile, "2816 (2.0.0)");
  assert.equal(makeCard({columns: ["inverter"]})._rows()[0].cells.grid_profile, undefined);
});
