import type { Metadata } from "next";

import { LoginForm } from "./login-form";

export const metadata: Metadata = { title: "Sign in" };

export default async function LoginPage({
  searchParams,
}: {
  searchParams: Promise<{ next?: string }>;
}) {
  const { next } = await searchParams;
  // Only same-site paths: never an open redirect.
  const target = next && next.startsWith("/") && !next.startsWith("//") ? next : "/";
  return (
    <main className="grid min-h-dvh place-items-center px-4">
      <div className="w-full max-w-sm">
        <div className="mb-6 text-center">
          <div className="text-lg font-semibold">Switchboard</div>
          <p className="text-sm text-muted">Sign in to the admin console</p>
        </div>
        <LoginForm next={target} />
      </div>
    </main>
  );
}
