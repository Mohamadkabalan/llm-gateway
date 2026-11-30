"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";

import { Button } from "@/components/ui/button";
import { api } from "@/lib/api/browser";
import { cn } from "@/lib/utils";

const LINKS = [
  { href: "/", label: "Overview" },
  { href: "/teams", label: "Teams" },
  { href: "/keys", label: "Keys" },
  { href: "/usage", label: "Usage" },
  { href: "/prompts", label: "Prompts" },
  { href: "/routing", label: "Routing" },
  { href: "/audit", label: "Audit log" },
];

export function Nav({ username }: { username: string }) {
  const pathname = usePathname();
  const router = useRouter();

  async function signOut() {
    await api.POST("/admin/api/auth/logout");
    router.replace("/login");
    router.refresh();
  }

  return (
    <header className="border-b border-border bg-surface">
      <div className="mx-auto flex max-w-7xl items-center gap-6 px-4 sm:px-6">
        <Link href="/" className="py-3 text-sm font-semibold">
          Switchboard
        </Link>
        <nav aria-label="Main" className="flex flex-1 gap-1 overflow-x-auto">
          {LINKS.map(({ href, label }) => {
            const active = href === "/" ? pathname === "/" : pathname.startsWith(href);
            return (
              <Link
                key={href}
                href={href}
                aria-current={active ? "page" : undefined}
                className={cn(
                  "whitespace-nowrap border-b-2 px-2.5 py-3 text-sm",
                  active ? "border-accent font-medium text-text" : "border-transparent text-muted hover:text-text",
                )}
              >
                {label}
              </Link>
            );
          })}
        </nav>
        <div className="flex items-center gap-2 text-sm text-muted">
          <span className="hidden sm:inline">{username}</span>
          <Button variant="ghost" size="sm" onClick={signOut}>
            Sign out
          </Button>
        </div>
      </div>
    </header>
  );
}

export function PageHeader({ title, description, action }: { title: string; description?: string; action?: React.ReactNode }) {
  return (
    <div className="mb-6 flex flex-wrap items-end justify-between gap-4">
      <div>
        <h1 className="text-xl font-semibold">{title}</h1>
        {description ? <p className="mt-1 text-sm text-muted">{description}</p> : null}
      </div>
      {action}
    </div>
  );
}
