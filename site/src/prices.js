// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

// Reads the cost calculator's prices from the AWS Price List. The same code runs when
// the site is built (in Node) and when a reader asks for current prices (in the browser),
// so both read the same SKUs. Which SKU feeds which input is in src/data/cost-presets.json,
// next to the committed price the page falls back to.

export const OFFERS = {
  models: "AmazonBedrockFoundationModels",
  whatsapp: "AmazonPinpoint",
  guardrails: "AmazonBedrock",
};

export const offerUrl = (code) => `https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/${code}/current/us-east-1/index.json`;

// The on-demand USD price of the one product with this usage type (and model, when
// given), or null when there is none or more than one: a SKU that is renamed or split
// must fall back to the committed price, never to a guess.
export function findPrice(offer, usagetype, model) {
  const skus = Object.entries(offer?.products ?? {})
    .filter(([, p]) => p.attributes?.usagetype === usagetype && (!model || p.attributes?.model === model))
    .map(([sku]) => sku);
  if (skus.length !== 1) return null;
  const terms = Object.values(offer.terms?.OnDemand?.[skus[0]] ?? {});
  const dims = terms.flatMap((t) => Object.values(t.priceDimensions ?? {}));
  if (dims.length !== 1) return null;
  const usd = Number(dims[0].pricePerUnit?.USD);
  return Number.isFinite(usd) ? usd : null;
}

// Every price the page reads from the Price List, from the three offer files. A price
// that is not found is null and named in `missing`.
export function readPrices(presets, offers) {
  const missing = [];
  const pick = (name, value) => {
    if (value === null) missing.push(name);
    return value;
  };
  const models = presets.models.map((m) => ({
    input: pick(`${m.label} input`, findPrice(offers.models, m.priceList.input, m.priceList.model)),
    output: pick(`${m.label} output`, findPrice(offers.models, m.priceList.output, m.priceList.model)),
  }));
  const awsOutbound = pick("WhatsApp outbound fee", findPrice(offers.whatsapp, presets.whatsapp.priceList.awsOutbound));
  // The Price List quotes guardrail policies per text unit; the page asks per 1,000.
  const perUnit = presets.guardrails.priceList.map((u) => pick(u, findPrice(offers.guardrails, u)));
  const guardrailPrice = perUnit.includes(null) ? null : Math.round(perUnit.reduce((a, b) => a + b, 0) * 1000 * 1e6) / 1e6;
  return { models, awsOutbound, guardrailPrice, missing };
}

export async function fetchPrices(presets, { fetchFn = fetch, timeoutMs = 30000 } = {}) {
  const entries = await Promise.all(
    Object.entries(OFFERS).map(async ([key, code]) => {
      const res = await fetchFn(offerUrl(code), { signal: AbortSignal.timeout(timeoutMs) });
      if (!res.ok) throw new Error(`${code}: HTTP ${res.status}`);
      return [key, await res.json()];
    }),
  );
  return readPrices(presets, Object.fromEntries(entries));
}

// The committed prices, with each one the Price List returned put in its place.
export function mergePrices(presets, live) {
  const keep = (value, fallback) => (value === null || value === undefined ? fallback : value);
  return {
    models: presets.models.map((m, i) => ({
      label: m.label,
      input: keep(live?.models[i]?.input, m.input),
      output: keep(live?.models[i]?.output, m.output),
    })),
    awsOutbound: keep(live?.awsOutbound, presets.whatsapp.awsOutbound),
    guardrailPrice: keep(live?.guardrailPrice, presets.guardrails.price),
  };
}
