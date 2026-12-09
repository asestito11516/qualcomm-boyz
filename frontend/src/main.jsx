import { StrictMode, useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter, Link, Navigate, NavLink, Route, Routes } from "react-router-dom";

import { api } from "./api.js";
import { Empty, Icon } from "./components.jsx";
import Dashboard from "./pages/Dashboard.jsx";
import Overview from "./pages/Overview.jsx";
import Presets from "./pages/Presets.jsx";
import PresetEditor from "./pages/PresetEditor.jsx";
import RunDetail from "./pages/RunDetail.jsx";
import Runs from "./pages/Runs.jsx";
import Stations from "./pages/Stations.jsx";
import Summary from "./pages/Summary.jsx";
import Cluster from "./pages/Cluster.jsx";
import Designer from "./pages/Designer.jsx";
import { useApi } from "./useApi.js";
import "./styles.css";

// The pages, grouped by what an operator comes to do.
const NAV = [
  ["Monitor", [["/dashboard", "Dashboard", "gauge"], ["/", "Overview", "home"], ["/summary", "Lead summary", "file"]]],
  ["Tests", [["/presets", "Presets", "file"], ["/runs", "Runs", "activity"]]],
  ["Hardware", [["/cluster", "Cluster", "cluster"], ["/designer", "Designer", "edit"], ["/stations", "Stations", "server"]]],
];

// Whether the cluster is up, on every page.
function ClusterStatus() {
  const cluster = useApi(api.cluster, { interval: 5000 });
  const nodes = cluster.data?.nodes ?? [];
  const online = nodes.filter((n) => n.online).length;
  let tone = "neutral";
  let text = "Checking agent pipeline…";
  if (cluster.error) {
    tone = "bad";
    text = "Server unreachable";
  } else if (cluster.data) {
    tone = nodes.length && online === nodes.length ? "good" : online ? "warn" : "bad";
    text = `Agent pipeline: ${online}/${nodes.length} online`;
  }
  return (
    <Link to="/cluster" className={`side-status tone-${tone}`}>
      <span className="side-dot" aria-hidden="true" />
      {text}
    </Link>
  );
}

// Light, dark, or whatever the system uses. The choice is kept in this
// browser; index.html applies it before the first paint.
const THEMES = [["system", "System", "screen"], ["light", "Light", "sun"], ["dark", "Dark", "moon"]];

function ThemeSwitch() {
  const [theme, setTheme] = useState(() => {
    try {
      return localStorage.getItem("teststation.theme") ?? "system";
    } catch {
      return "system";
    }
  });
  useEffect(() => {
    const root = document.documentElement;
    if (theme === "system") root.removeAttribute("data-theme");
    else root.setAttribute("data-theme", theme);
    try {
      localStorage.setItem("teststation.theme", theme);
    } catch {
      /* Storage blocked: the theme still applies until the page closes. */
    }
  }, [theme]);
  return (
    <div className="segmented theme-switch" role="radiogroup" aria-label="Theme">
      {THEMES.map(([value, label, icon]) => (
        <button key={value} type="button" role="radio" aria-checked={theme === value} title={label}
          className={theme === value ? "on" : ""} onClick={() => setTheme(value)}>
          <Icon name={icon} size={14} />{label}
        </button>
      ))}
    </div>
  );
}

function Layout({ children }) {
  return (
    <div className="shell">
      <nav className="sidebar" aria-label="Main">
        <Link to="/dashboard" className="brand">
          <span className="brand-mark"><Icon name="chip" size={20} /></span>
          <span>
            <span className="brand-name">Test Station</span>
            <span className="brand-sub">Arduino UNO Q cluster</span>
          </span>
        </Link>
        <div className="nav-sections">
          {NAV.map(([section, links]) => (
            <div key={section} className="nav-section">
              <p className="nav-label">{section}</p>
              <ul>
                {links.map(([to, label, icon]) => (
                  <li key={to}>
                    <NavLink to={to} end={to === "/"}><Icon name={icon} size={18} />{label}</NavLink>
                  </li>
                ))}
              </ul>
            </div>
          ))}
        </div>
        <ThemeSwitch />
        <ClusterStatus />
      </nav>
      <main className="content">{children}</main>
    </div>
  );
}

function NotFound() {
  return (
    <Empty icon="question" title="Page not found">
      <Link to="/dashboard">Go to the dashboard</Link>
    </Empty>
  );
}

createRoot(document.getElementById("root")).render(
  <StrictMode>
    <BrowserRouter>
      <Layout>
        <Routes>
          <Route path="/" element={<Overview />} />
          <Route path="/dashboard" element={<Dashboard />} />
          <Route path="/presets" element={<Presets />} />
          <Route path="/presets/new" element={<PresetEditor />} />
          <Route path="/presets/:id" element={<Presets />} />
          <Route path="/presets/:id/edit" element={<PresetEditor />} />
          <Route path="/runs" element={<Runs />} />
          <Route path="/runs/:file" element={<Runs />} />
          <Route path="/runs/:file/detail" element={<RunDetail />} />
          <Route path="/cluster" element={<Cluster />} />
          <Route path="/designer" element={<Designer />} />
          <Route path="/stations" element={<Stations />} />
          <Route path="/summary" element={<Summary />} />
          <Route path="/station-communication" element={<Navigate to="/cluster" replace />} />
          <Route path="*" element={<NotFound />} />
        </Routes>
      </Layout>
    </BrowserRouter>
  </StrictMode>,
);
