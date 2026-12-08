import { Activity, BookOpen, BookOpenCheck, LibraryBig, Sprout } from "lucide-react";
import { Link, Outlet, useLocation } from "react-router-dom";

import { cn } from "../lib/utils";

const NAV = [
  { to: "/courses", label: "学习书架", icon: LibraryBig },
  { to: "/studio", label: "学习计划", icon: Sprout },
  { to: "/eval", label: "答疑回顾", icon: Activity },
  { to: "/evidence-review", label: "核对课程原文", icon: BookOpenCheck },
];

export function Shell() {
  const { pathname } = useLocation();
  const onBookPage = pathname.startsWith("/books/");
  const activeIndex = NAV.findIndex(({ to }) => pathname === to || pathname.startsWith(`${to}/`));
  const selectedIndex = onBookPage ? 0 : activeIndex;

  return (
    <div className="relative flex h-full flex-col text-foreground lg:flex-row">
      <a href="#main-content" className="sr-only focus:not-sr-only focus:absolute focus:z-50 focus:m-2 focus:rounded-md focus:bg-card focus:p-3">
        跳到正文
      </a>
      <header className="shell-chrome z-30 flex shrink-0 flex-wrap items-center justify-between gap-x-3 px-3 pt-2 lg:w-[216px] lg:flex-col lg:flex-nowrap lg:items-stretch lg:justify-start lg:gap-8 lg:px-[18px] lg:pt-7 lg:pb-5">
        <Link to="/courses" viewTransition className="flex min-h-11 w-fit items-center gap-3 rounded-md px-2 text-lg font-semibold text-white">
          <BookOpen size={27} strokeWidth={1.7} className="text-[#a7d8c9]" aria-hidden="true" />
          AI 课堂
        </Link>
        <nav aria-label="主导航" className="grid w-full grid-cols-4 gap-1 pb-2 lg:gap-1 lg:grid-cols-1 lg:pb-0">
          {NAV.map(({ to, label, icon: Icon }, index) => {
            const current = pathname === to;
            const active = index === selectedIndex;
            return (
              <Link
                key={to}
                to={to}
                viewTransition
                aria-current={current ? "page" : active ? "location" : undefined}
                className={cn(
                  "flex min-h-11 items-center justify-center gap-1.5 rounded-lg px-1 text-xs font-medium transition-colors sm:gap-2 sm:text-sm lg:justify-start lg:gap-3 lg:px-3 lg:py-3",
                  active
                    ? "bg-[#cce9dd] font-semibold text-[#174638]"
                    : "text-[#cedde2] hover:bg-[#244552] hover:text-white",
                )}
              >
                <Icon size={18} aria-hidden="true" />
                {label}
              </Link>
            );
          })}
        </nav>
        <div className="mt-auto hidden gap-2 border-t border-[#35505c] px-2 pt-5 lg:flex">
          <BookOpen size={15} className="mt-1 shrink-0 text-[#a7d8c9]" aria-hidden="true" />
          <p className="text-xs leading-relaxed text-[#b3c9d1]">从一个问题开始<br />逐步建立自己的理解</p>
        </div>
      </header>
      <main id="main-content" tabIndex={-1} className="route-content min-h-0 min-w-0 flex-1 overflow-y-auto">
        <Outlet />
      </main>
    </div>
  );
}
