// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import assert from "node:assert/strict";
import test from "node:test";
import presets from "../src/data/cost-presets.json" with { type: "json" };
import { OFFERS, fetchPrices, findPrice, mergePrices, offerUrl, readPrices } from "../src/prices.js";

// A Price List offer file with only the fields the page reads.
function offer(products) {
  const out = { products: {}, terms: { OnDemand: {} } };
  products.forEach(([usagetype, usd, model], i) => {
    const sku = `SKU${i}`;
    out.products[sku] = { attributes: { usagetype, ...(model ? { model } : {}) } };
    out.terms.OnDemand[sku] = { [`${sku}.T`]: { priceDimensions: { [`${sku}.T.D`]: { pricePerUnit: { USD: String(usd) } } } } };
  });
  return out;
}

function offersFor(scale = 1) {
  const models = presets.models.flatMap((m) => [
    [m.priceList.input, m.input * scale, m.priceList.model],
    [m.priceList.output, m.output * scale, m.priceList.model],
  ]);
  return {
    models: offer([...models, ["USE1-MP:USE1_input_tokens_standard-Units", 99, "Another model"]]),
    whatsapp: offer([[presets.whatsapp.priceList.awsOutbound, 0.005 * scale]]),
    guardrails: offer([
      ["USE1-Guardrail-ContentPolicyUnitsConsumed", 0.00015 * scale],
      ["USE1-Guardrail-SensitiveInformationPolicyPaidUnitsConsumed", 0.0001 * scale],
    ]),
  };
}

test("findPrice picks the one product with the usage type and model", () => {
  const o = offer([["U", 1, "A"], ["U", 2, "B"], ["V", 3]]);
  assert.equal(findPrice(o, "U", "B"), 2);
  assert.equal(findPrice(o, "V"), 3);
});

test("findPrice returns null when the SKU is missing or ambiguous", () => {
  const o = offer([["U", 1, "A"], ["U", 2, "B"]]);
  assert.equal(findPrice(o, "U"), null);
  assert.equal(findPrice(o, "W"), null);
  assert.equal(findPrice(undefined, "U"), null);
});

test("readPrices reads every input the page fills, with guardrails per 1,000 text units", () => {
  const live = readPrices(presets, offersFor());
  assert.deepEqual(live.missing, []);
  assert.deepEqual(live.models, presets.models.map((m) => ({ input: m.input, output: m.output })));
  assert.equal(live.awsOutbound, presets.whatsapp.awsOutbound);
  assert.equal(live.guardrailPrice, presets.guardrails.price);
});

test("a price the Price List no longer lists keeps the committed one", () => {
  const offers = offersFor(2);
  offers.whatsapp = offer([]);
  const live = readPrices(presets, offers);
  assert.deepEqual(live.missing, ["WhatsApp outbound fee"]);
  const merged = mergePrices(presets, live);
  assert.equal(merged.awsOutbound, presets.whatsapp.awsOutbound);
  assert.equal(merged.models[0].input, presets.models[0].input * 2);
  assert.equal(mergePrices(presets, null).guardrailPrice, presets.guardrails.price);
});

test("fetchPrices reads the three us-east-1 offer files and fails on an HTTP error", async () => {
  const offers = offersFor();
  const urls = [];
  const byUrl = Object.fromEntries(Object.entries(OFFERS).map(([k, code]) => [offerUrl(code), offers[k]]));
  const ok = async (url) => (urls.push(url), { ok: true, json: async () => byUrl[url] });
  assert.deepEqual((await fetchPrices(presets, { fetchFn: ok })).missing, []);
  assert.deepEqual(urls.sort(), Object.keys(byUrl).sort());
  const down = async () => ({ ok: false, status: 503 });
  await assert.rejects(fetchPrices(presets, { fetchFn: down }), /HTTP 503/);
});
