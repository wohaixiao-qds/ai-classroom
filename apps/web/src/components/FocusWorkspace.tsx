import { ArrowLeft, ArrowUpRight } from "lucide-react";
import { createContext, useCallback, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import type { ReactNode } from "react";

import { Button } from "./ui/button";
import "./focus-workspace.css";

type FocusView = { id: string; title: string };
type Region = { id: string; label: string; summary?: string };
type FocusContext = {
  active: FocusView | null;
  enter: (id: string, title: string, trigger?: HTMLElement | null) => void;
  exit: () => void;
  register: (region: Region) => () => void;
};
const FocusContext = createContext<FocusContext | null>(null);

export function useFocusWorkspace() {
  const value = useContext(FocusContext);
  if (!value) throw new Error("Focus views must be inside a FocusWorkspace.");
  return value;
}

/** Keep readers mounted so drafts and native disclosure state survive a view switch. */
export function FocusWorkspace({ children, className = "", overviewLabel = "返回概览" }: {
  children: ReactNode;
  className?: string;
  overviewLabel?: string;
}) {
  const [active, setActive] = useState<FocusView | null>(null);
  const [regions, setRegions] = useState<Region[]>([]);
  const root = useRef<HTMLDivElement>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const origin = useRef<{ trigger: HTMLElement | null; scroller: Element; top: number } | null>(null);
  const lastViews = useRef(new Map<string, string>());
  const restore = useRef(false);
  const enter = useCallback((id: string, title: string, trigger?: HTMLElement | null) => {
    if (!origin.current) {
      const scroller = root.current?.closest(".route-content") ?? document.scrollingElement;
      if (scroller) origin.current = {
        scroller, top: scroller.scrollTop,
        trigger: trigger ?? (document.activeElement instanceof HTMLElement ? document.activeElement : null),
      };
    }
    lastViews.current.set(id, title);
    setActive({ id, title });
  }, []);
  const exit = useCallback(() => { restore.current = true; setActive(null); }, []);
  const register = useCallback((region: Region) => {
    setRegions((current) => [...current.filter((item) => item.id !== region.id), region]);
    return () => setRegions((current) => current.filter((item) => item.id !== region.id));
  }, []);

  useLayoutEffect(() => {
    if (active) {
      heading.current?.focus({ preventScroll: true });
      root.current?.scrollIntoView({ block: "start", behavior: "instant" });
    } else if (restore.current) {
      restore.current = false;
      const saved = origin.current;
      origin.current = null;
      if (saved) {
        saved.trigger?.focus({ preventScroll: true });
        saved.scroller.scrollTo({ top: saved.top, behavior: "instant" });
      }
    }
  }, [active]);

  useEffect(() => {
    if (!active) return;
    const escape = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || event.defaultPrevented || event.isComposing) return;
      const target = event.target;
      if (target instanceof Element && target.closest('input, textarea, select, [contenteditable="true"], [role="dialog"]')) return;
      event.preventDefault(); exit();
    };
    document.addEventListener("keydown", escape);
    return () => document.removeEventListener("keydown", escape);
  }, [active, exit]);

  const context = useMemo(() => ({ active, enter, exit, register }), [active, enter, exit, register]);
  return <FocusContext.Provider value={context}>
    <div ref={root} className={`focus-workspace ${className}`} data-focused={active?.id}>
      {active && <div className="focus-toolbar">
        <div className="focus-toolbar-heading">
          <Button type="button" variant="outline" onClick={exit}><ArrowLeft size={16} aria-hidden="true" />{overviewLabel}</Button>
          <h2 ref={heading} tabIndex={-1}>{active.title}</h2>
        </div>
        {regions.some((region) => region.id !== active.id) && <nav className="focus-switches" aria-label="切换查看">
          {regions.filter((region) => region.id !== active.id).map((region) => <button type="button" key={region.id}
            onClick={() => enter(region.id, lastViews.current.get(region.id) ?? region.label)}>
            <span><strong>{region.label}</strong>{region.summary && <small>{region.summary}</small>}</span>
            <ArrowUpRight size={16} aria-hidden="true" />
          </button>)}
        </nav>}
      </div>}
      {children}
    </div>
  </FocusContext.Provider>;
}

export function FocusRegion({ id, label, summary, children, className = "" }: Region & { children: ReactNode; className?: string }) {
  const { active, register } = useFocusWorkspace();
  useEffect(() => register({ id, label, summary }), [id, label, summary, register]);
  return <div className={`focus-region ${className}`} hidden={active !== null && active.id !== id} data-focus-region={id}>{children}</div>;
}
