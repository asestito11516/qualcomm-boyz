import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter, NavLink, Route, Routes } from "react-router-dom";

import Overview from "./pages/Overview.jsx";
import Presets from "./pages/Presets.jsx";
import PresetEditor from "./pages/PresetEditor.jsx";
import Runs from "./pages/Runs.jsx";
import Stations from "./pages/Stations.jsx";
import Cluster from "./pages/Cluster.jsx";
import "./styles.css";

const NAV = [
  ["/", "Overview"],
  ["/presets", "Presets"],
  ["/runs", "Runs"],
  ["/cluster", "Cluster"],
  ["/stations", "Stations"],
];

function Layout({ children }) {
  return (
    <div className="shell">
      <nav className="sidebar" aria-label="Main">
        <div className="brand">
          <span className="brand-mark" aria-hidden="true">◧</span>
          <span>Test Station</span>
        </div>
        <ul>
          {NAV.map(([to, label]) => (
            <li key={to}>
              <NavLink to={to} end={to === "/"}>{label}</NavLink>
            </li>
          ))}
        </ul>
        <p className="sidebar-foot muted small">Arduino UNO Q cluster</p>
      </nav>
      <main className="content">{children}</main>
    </div>
  );
}

function NotFound() {
  return <h1>Page not found</h1>;
}

createRoot(document.getElementById("root")).render(
  <StrictMode>
    <BrowserRouter>
      <Layout>
        <Routes>
          <Route path="/" element={<Overview />} />
          <Route path="/presets" element={<Presets />} />
          <Route path="/presets/new" element={<PresetEditor />} />
          <Route path="/presets/:id" element={<Presets />} />
          <Route path="/presets/:id/edit" element={<PresetEditor />} />
          <Route path="/runs" element={<Runs />} />
          <Route path="/runs/:file" element={<Runs />} />
          <Route path="/cluster" element={<Cluster />} />
          <Route path="/stations" element={<Stations />} />
          <Route path="*" element={<NotFound />} />
        </Routes>
      </Layout>
    </BrowserRouter>
  </StrictMode>,
);
