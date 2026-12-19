import { useEffect, useState } from "react";
import { Link, Route, Routes } from "react-router-dom";

const NAV_ROUTES = [
  { path: "/", label: "Overview" },
  { path: "/datasets", label: "Dataset Explorer" },
  { path: "/preprocessing", label: "Preprocessing" },
  { path: "/mining", label: "Mining Console" },
  { path: "/motifs", label: "Motif Catalogue" },
  { path: "/alerts", label: "Alerts & Chains" },
  { path: "/comparison", label: "Comparison" },
  { path: "/performance", label: "Performance" },
  { path: "/reports", label: "Reports" },
] as const;

function EmptyPhaseNotice({ title }: { title: string }) {
  return (
    <section className="rounded border border-neutral-200 bg-white p-6 dark:border-neutral-800 dark:bg-neutral-900">
      <h1 className="text-lg font-semibold tracking-tight">{title}</h1>
      <p className="mt-2 max-w-2xl text-sm text-neutral-600 dark:text-neutral-400">
        No recorded runs are available yet. This scaffold was initialized in Phase 1; real data and
        API-backed views are wired in Phases 4 and 5 once pipeline runs exist in the results
        registry.
      </p>
    </section>
  );
}

export function App() {
  const [dark, setDark] = useState(false);

  useEffect(() => {
    document.documentElement.classList.toggle("dark", dark);
  }, [dark]);

  return (
    <div className="min-h-screen bg-neutral-50 text-neutral-900 dark:bg-neutral-950 dark:text-neutral-100">
      <header className="border-b border-neutral-200 bg-white dark:border-neutral-800 dark:bg-neutral-900">
        <div className="mx-auto flex max-w-7xl items-center justify-between px-4 py-3">
          <div className="flex items-center gap-3">
            <span className="font-mono text-sm font-semibold text-accent dark:text-accent-dark">
              ProvChain
            </span>
            <span className="rounded border border-neutral-300 px-1.5 py-0.5 text-xs text-neutral-600 dark:border-neutral-700 dark:text-neutral-400">
              Phase 1 Scaffold
            </span>
          </div>
          <button
            type="button"
            onClick={() => setDark((prev) => !prev)}
            className="rounded border border-neutral-300 px-2.5 py-1 text-xs font-medium hover:bg-neutral-100 dark:border-neutral-700 dark:hover:bg-neutral-800"
            aria-label="Toggle color theme"
          >
            {dark ? "Light theme" : "Dark theme"}
          </button>
        </div>
        <nav
          aria-label="Primary navigation"
          className="mx-auto flex max-w-7xl gap-4 overflow-x-auto px-4 pb-2 text-xs text-neutral-600 dark:text-neutral-400"
        >
          {NAV_ROUTES.map((item) => (
            <Link
              key={item.path}
              to={item.path}
              className="whitespace-nowrap hover:text-accent dark:hover:text-accent-dark"
            >
              {item.label}
            </Link>
          ))}
        </nav>
      </header>
      <main className="mx-auto max-w-7xl px-4 py-6">
        <Routes>
          <Route path="/" element={<EmptyPhaseNotice title="Overview" />} />
          {NAV_ROUTES.slice(1).map((item) => (
            <Route
              key={item.path}
              path={item.path}
              element={<EmptyPhaseNotice title={item.label} />}
            />
          ))}
        </Routes>
      </main>
    </div>
  );
}
