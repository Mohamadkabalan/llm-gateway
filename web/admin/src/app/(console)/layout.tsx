import type { ReactNode } from "react";

import { Nav } from "@/components/nav";
import { load, serverApi } from "@/lib/api/server";

export const dynamic = "force-dynamic";

export default async function ConsoleLayout({ children }: { children: ReactNode }) {
  const me = await load((await serverApi()).GET("/admin/api/auth/me"));
  return (
    <>
      <Nav username={me.username} />
      <main className="mx-auto max-w-7xl px-4 py-8 sm:px-6">{children}</main>
    </>
  );
}
