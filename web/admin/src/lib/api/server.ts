// The admin API from server components: direct to ADMIN_API_URL on the internal
// network, with the browser's session cookie forwarded. Reads only; changes go through
// the browser client, so they carry the CSRF defences.
import createClient from "openapi-fetch";
import { cookies, headers } from "next/headers";
import { redirect } from "next/navigation";

import type { paths } from "./schema";

export const SESSION_COOKIE = "sb_admin_session";

export function adminApiUrl(): string {
  return process.env.ADMIN_API_URL ?? "http://127.0.0.1:7082";
}

export async function serverApi() {
  const session = (await cookies()).get(SESSION_COOKIE)?.value;
  const forwardedFor = (await headers()).get("x-forwarded-for");
  return createClient<paths>({
    baseUrl: adminApiUrl(),
    cache: "no-store",
    headers: {
      ...(session ? { cookie: `${SESSION_COOKIE}=${session}` } : {}),
      ...(forwardedFor ? { "x-forwarded-for": forwardedFor } : {}),
    },
  });
}

/** The data of a GET, or a redirect to /login when the session is gone. */
export async function load<T>(
  call: Promise<{ data?: T; error?: unknown; response: Response }>,
): Promise<T> {
  const { data, error, response } = await call;
  if (response.status === 401) redirect("/login");
  if (data === undefined) {
    const message =
      typeof error === "object" && error !== null && "error" in error
        ? String((error as { error: { message: string } }).error.message)
        : `admin API returned ${response.status}`;
    throw new Error(message);
  }
  return data;
}
