// The card simulator: POST a UID to a running box and see exactly what the
// playback rules decide. Works with `phoniebox serve --fake` on your laptop,
// so the behaviour can be checked without a Pi or an RFID reader.
//
//   node tools/simulate.js A1B2C3D4 --hold --remove --base http://localhost:8080

const args = process.argv.slice(2);
const flags = new Set(args.filter((a) => a.startsWith("--")));
const positional = args.filter((a) => !a.startsWith("--"));
const baseIndex = args.indexOf("--base");
const base = baseIndex >= 0 ? args[baseIndex + 1] : "http://127.0.0.1:8080";
const uids = positional.filter((a) => a !== base);

if (uids.length === 0) {
  console.error("usage: node tools/simulate.js <UID> [<UID>...] [--hold] [--remove] [--base URL]");
  process.exit(2);
}

async function post(path, body) {
  const response = await fetch(base + path, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body ?? {}),
  });
  const text = await response.text();
  let data;
  try {
    data = JSON.parse(text);
  } catch {
    data = text;
  }
  return { status: response.status, data };
}

function describe(result) {
  if (!result || typeof result !== "object") return String(result);
  const bits = [result.action];
  if (result.track_index !== undefined) bits.push(`track ${result.track_index}`);
  if (result.position !== undefined) bits.push(`at ${Number(result.position).toFixed(1)}s`);
  if (result.reason) bits.push(`(${result.reason})`);
  return bits.join(" ");
}

(async () => {
  for (const uid of uids) {
    const scan = await post("/api/test/card", { uid, hold: flags.has("--hold") });
    console.log(`scan   ${uid.padEnd(16)} ${scan.status} ${describe(scan.data)}`);
    if (flags.has("--remove")) {
      const removal = await post("/api/test/remove", { uid });
      console.log(`remove ${uid.padEnd(16)} ${removal.status} ${describe(removal.data)}`);
    }
  }
  const player = await fetch(base + "/api/player").then((r) => r.json());
  console.log("player:", JSON.stringify(player.player ?? player));
})().catch((error) => {
  console.error("simulator failed:", error.message);
  process.exit(1);
});
