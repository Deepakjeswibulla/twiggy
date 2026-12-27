"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useAuth } from "@/lib/auth";

const links = [
  { href: "/", label: "Genie" },
  { href: "/explore", label: "Explore" },
  { href: "/orders", label: "My Orders" },
  { href: "/profile", label: "Profile" },
];

export default function AppShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const { user, logout } = useAuth();

  // The chat route is a fixed-height workspace: the page itself never scrolls, the
  // conversation and the cart scroll independently inside it.
  const isChatWorkspace = pathname === "/";

  return (
    <div className="flex h-dvh flex-col overflow-hidden">
      <header className="z-30 shrink-0 border-b border-stone-200 bg-white/90 backdrop-blur">
        <div className="mx-auto flex h-14 max-w-7xl items-center gap-4 px-4">
          <Link href="/" className="flex items-center gap-2">
            <span className="grid h-8 w-8 place-items-center rounded-xl bg-brand-600 text-lg">🧞</span>
            <span className="text-lg font-semibold tracking-tight">
              Twiggy <span className="text-brand-600">Genie</span>
            </span>
          </Link>
          <nav className="ml-4 hidden items-center gap-1 md:flex">
            {links.map((link) => {
              const active = pathname === link.href;
              return (
                <Link
                  key={link.href}
                  href={link.href}
                  className={`rounded-lg px-3 py-1.5 text-sm transition ${
                    active ? "bg-brand-50 font-medium text-brand-700" : "text-stone-600 hover:bg-stone-100"
                  }`}
                >
                  {link.label}
                </Link>
              );
            })}
          </nav>
          <div className="ml-auto flex items-center gap-3">
            {user ? (
              <>
                <span className="hidden text-sm text-stone-600 sm:inline">
                  {user.name} · {user.diet}
                  {user.allergens.length ? ` · no ${user.allergens.join(", ")}` : ""}
                </span>
                <button className="btn-secondary" onClick={logout}>
                  Sign out
                </button>
              </>
            ) : (
              <Link href="/login" className="btn-primary">
                Sign in
              </Link>
            )}
          </div>
        </div>
        <nav className="flex items-center gap-1 overflow-x-auto border-t border-stone-100 px-4 py-1.5 md:hidden">
          {links.map((link) => (
            <Link
              key={link.href}
              href={link.href}
              className={`whitespace-nowrap rounded-lg px-3 py-1 text-sm ${
                pathname === link.href ? "bg-brand-50 font-medium text-brand-700" : "text-stone-600"
              }`}
            >
              {link.label}
            </Link>
          ))}
        </nav>
      </header>
      <main
        className={`mx-auto flex min-h-0 w-full max-w-7xl flex-1 flex-col px-4 py-4 ${
          isChatWorkspace ? "overflow-hidden" : "overflow-y-auto"
        }`}
      >
        {children}
      </main>
    </div>
  );
}
