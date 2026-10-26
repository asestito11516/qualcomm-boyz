// Safety limits of every station (config/stations/*.json).
import { api } from "../api.js";
import { Badge, Callout, Card, ErrorBox, Spinner, Table } from "../components.jsx";
import { useApi } from "../useApi.js";

export default function Stations() {
  const stations = useApi(api.stations);
  const list = stations.data ?? [];
  const broken = list.filter((s) => !s.valid);

  return (
    <>
      <header className="page-head">
        <h1>Stations</h1>
        <div className="actions">
          <button type="button" className="button" onClick={stations.reload}>Refresh</button>
        </div>
      </header>
      <ErrorBox error={stations.error} />
      <Callout tone="warn">
        These are example development limits, not verified production-safe values for the UNO Q.
        Confirm real limits with the hardware owner before connecting circuitry.
      </Callout>
      {stations.loading && !stations.data ? (
        <Spinner />
      ) : (
        <Card title="Safety limits">
          <Table
            headers={["Station", "File", "Max voltage", "Max current", "Allowed pins", "Temperature ceiling", "Max retries"]}
            rows={list.filter((s) => s.valid).map(({ file, limits: l }) => [
              <strong>{l.station_id}</strong>, <code>{file}</code>, `${l.max_voltage_v} V`,
              `${l.max_current_a * 1000} mA`, l.allowed_pins.length ? l.allowed_pins.join(", ") : "none",
              `${l.temperature_ceiling_c} °C`, l.max_retries,
            ])}
            empty="No station files in config/stations/."
          />
          <p className="muted small">
            The executor node enforces one of these with
            {" "}<code>teststation node --role executor --limits config/stations/station_1.json</code>.
            Without <code>--limits</code> it rejects every pin command.
          </p>
        </Card>
      )}
      {broken.map((s) => (
        <Callout key={s.file} tone="bad">
          <Badge status="invalid">invalid</Badge> <code>{s.file}</code>: {s.error}
        </Callout>
      ))}
    </>
  );
}
