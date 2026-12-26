// Open a CodePlugger codeplug.yaml with RadioFoundry's own Codeplug Editor code (a checkout of
// github.com/radiofoundry/radiofoundry), then validate and encode it as the editor does before writing a radio.
// Prints one JSON line; tests/test_radiofoundry_importer.py checks it.
// Usage: node radiofoundry_check.mjs <radiofoundry>/site <codeplug.yaml>
import { readFileSync } from "node:fs";
import { pathToFileURL } from "node:url";
const [site, file] = process.argv.slice(2);
const js = name => pathToFileURL(`${site}/static/js/codeplug/${name}`).href;
const { empty, validate, encode } = await import(js("model.js"));
const { importQdmr } = await import(js("qdmr.js"));
const { KINDS } = await import(js("modes.js"));   // modeSettings are kept by kind id; named here by the YAML's names
const m = empty();
const out = { imported: importQdmr(m, readFileSync(file, "utf8")) };
out.validate = validate(m);
try {
  const image = encode(m);
  out.encoded = image?.bytes?.length ?? image?.length ?? image?.byteLength ?? null;   // a CodeplugImage
} catch (e) {
  out.encodeError = String(e && e.message || e);
}
const channels = (m.channels || []).filter(Boolean);
out.channels = channels.length;
out.kinds = [...new Set(channels.map(c => c.mode ?? c.kind))].map(String).sort();
out.zones = (m.zones || []).filter(Boolean).length;
out.dmrId = m.general?.dmrId ?? null;
out.modeSettings = Object.fromEntries(Object.entries(m.modeSettings || {})
  .map(([id, v]) => [KINDS.find(k => String(k.id) === id)?.short ?? id, v]));
out.channelKinds = [...new Set(channels.map(c => KINDS.find(k => k.id === c.kind)?.short ?? (c.kind ? c.kind : "none")))].map(String).sort();
console.log(JSON.stringify(out));
