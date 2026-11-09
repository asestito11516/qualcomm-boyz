// Safety limits of every station (config/stations/*.json), one card each.
import { api } from "../api.js";
import { Callout, Card, CommandLine, Empty, ErrorBox, Icon, PageHeader, Spinner, Tile } from "../components.jsx";
import { useApi } from "../useApi.js";

function StationCard({ file, limits: l }) {
  return (
    <Card icon="server" title={l.station_id} subtitle={<code>{file}</code>}>
      <div className="tiles">
        <Tile icon="bolt" label="Max voltage">{l.max_voltage_v} V</Tile>
        <Tile icon="plug" label="Max current">{l.max_current_a * 1000} mA</Tile>
        <Tile icon="thermo" label="Temperature ceiling">{l.temperature_ceiling_c} °C</Tile>
        <Tile icon="refresh" label="Max retries">{l.max_retries}</Tile>
      </div>
      <h3>Allowed pins</h3>
      {l.allowed_pins.length ? (
        <div className="chips">{l.allowed_pins.map((pin) => <span key={pin} className="chip mono">{pin}</span>)}</div>
      ) : (
        <p className="muted small">None: every pin command is rejected.</p>
      )}
    </Card>
  );
}

export default function Stations() {
  const stations = useApi(api.stations);
  const list = stations.data ?? [];
  const valid = list.filter((s) => s.valid);
  const broken = list.filter((s) => !s.valid);

  return (
    <>
      <PageHeader
        title="Stations"
        subtitle="The safety limits each station's executor enforces before touching hardware."
        actions={<button type="button" className="button" onClick={stations.reload}><Icon name="refresh" size={16} />Refresh</button>}
      />
      <ErrorBox error={stations.error} />
      <Callout tone="warn" title="Example limits">
        These are development values, not verified production-safe limits for the UNO Q. Confirm real limits
        with the hardware owner before connecting circuitry.
      </Callout>
      {broken.map((s) => (
        <Callout key={s.file} tone="bad" title={`${s.file} is not valid`}>{s.error}</Callout>
      ))}
      {stations.loading && !stations.data ? (
        <Spinner />
      ) : valid.length === 0 ? (
        <Card><Empty icon="server" title="No stations yet">Add a limits file to config/stations/.</Empty></Card>
      ) : (
        <div className="station-grid">
          {valid.map((s) => <StationCard key={s.file} {...s} />)}
        </div>
      )}
      <Card icon="info" title="How the limits are used">
        <p className="muted">
          The executor node loads one station file and checks every command against it. Without{" "}
          <code>--limits</code> it rejects every pin command.
        </p>
        <CommandLine command="teststation node --role executor --limits config/stations/station_1.json" />
      </Card>
    </>
  );
}
