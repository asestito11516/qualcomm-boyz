// Turning preset and run data into the words shown on the page.

export const hex = (n) => "0x" + n.toString(16).toUpperCase().padStart(2, "0");

// "2026-10-19T09:20:47.030000+00:00" -> "2026-10-19 09:20:47 UTC".
export function formatTime(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toISOString().replace("T", " ").replace(/\.\d+Z$/, " UTC").replace(/Z$/, " UTC");
}

// "2026-11-03T10:00:00Z" -> "just now", "40 s ago", "5 min ago", "3 h ago",
// "15 days ago", or the date for anything older than a month. now is
// Date.now().
export function timeAgo(iso, now) {
  if (!iso) return "time unknown";
  const then = new Date(iso).getTime();
  if (Number.isNaN(then)) return iso;
  const s = Math.max(0, Math.round((now - then) / 1000));
  if (s < 5) return "just now";
  if (s < 60) return `${s} s ago`;
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  if (s < 86400 * 2) return "yesterday";
  if (s < 86400 * 31) return `${Math.floor(s / 86400)} days ago`;
  return new Date(iso).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
}

// What a step does and what makes it pass, e.g.
// ["Read sense (D3)", "is high"]. The second is "" for steps that check
// nothing.
export function describeStep(step, preset) {
  const pins = preset.connections?.pins ?? {};
  const devices = preset.connections?.i2c ?? {};
  const pin = (name) => `${name} (${pins[name] ?? "?"})`;
  const dev = (name) => `${name} (${devices[name] ? hex(devices[name].address) : "?"})`;
  switch (step.action) {
    case "gpio_write":
      return [`Set ${pin(step.pin)} ${step.value}`, ""];
    case "gpio_read":
      return [`Read ${pin(step.pin)}`, step.expect ? `is ${step.expect}` : ""];
    case "delay":
      return [`Wait ${step.ms} ms`, ""];
    case "i2c_scan":
      return [`Look for ${dev(step.device)}`, step.expect ? "responds" : "does not respond"];
    case "i2c_read": {
      const unit = step.unit ? " " + step.unit : "";
      let check = "";
      if (step.expect != null) check = `equals ${step.expect}${unit}`;
      else if (step.min != null && step.max != null) check = `${step.min} to ${step.max}${unit}`;
      else if (step.min != null) check = `at least ${step.min}${unit}`;
      else if (step.max != null) check = `at most ${step.max}${unit}`;
      const bytes = step.length === 1 ? "1 byte" : `${step.length} bytes`;
      return [`Read ${bytes} from register ${hex(step.register)} of ${dev(step.device)}`, check];
    }
    default:
      return [step.action, ""];
  }
}

export const STEP_STATUS_LABEL = {
  passed: "Passed",
  failed: "Failed",
  missing: "Missing",
  recorded: "Recorded",
  no_reading: "No reading",
};
