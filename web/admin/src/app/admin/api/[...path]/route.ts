// Same-origin proxy to the admin API: the browser calls /admin/api/* on the UI's
// origin and this forwards it on the internal network (PLAN.md §11, §13). Only the
// headers the admin API needs cross: the session cookie, the CSRF defences (Origin,
// content type, X-Switchboard-CSRF) and the client address. Set-Cookie comes back.
import type { NextRequest } from "next/server";

import { adminApiUrl } from "@/lib/api/server";

const FORWARDED = ["cookie", "content-type", "origin", "x-switchboard-csrf", "accept"];
const RETURNED = ["content-type", "set-cookie", "cache-control", "retry-after", "www-authenticate"];

async function forward(request: NextRequest, path: string[]): Promise<Response> {
  const target = new URL(`/admin/api/${path.map(encodeURIComponent).join("/")}`, adminApiUrl());
  target.search = request.nextUrl.search;
  const headers = new Headers();
  for (const name of FORWARDED) {
    const value = request.headers.get(name);
    if (value !== null) headers.set(name, value);
  }
  const client = request.headers.get("x-forwarded-for")?.split(",")[0]?.trim();
  if (client) headers.set("x-forwarded-for", client);
  const hasBody = request.method !== "GET" && request.method !== "HEAD";
  let upstream: Response;
  try {
    upstream = await fetch(target, {
      method: request.method,
      headers,
      body: hasBody ? await request.arrayBuffer() : undefined,
      cache: "no-store",
      redirect: "manual",
    });
  } catch {
    return Response.json(
      { error: { message: "The admin API is unreachable.", code: "admin_api_unreachable" } },
      { status: 502 },
    );
  }
  const out = new Headers();
  for (const name of RETURNED) {
    if (name === "set-cookie") {
      for (const cookie of upstream.headers.getSetCookie()) out.append("set-cookie", cookie);
    } else {
      const value = upstream.headers.get(name);
      if (value !== null) out.set(name, value);
    }
  }
  return new Response(upstream.body, { status: upstream.status, headers: out });
}

type Context = { params: Promise<{ path: string[] }> };

async function handle(request: NextRequest, context: Context): Promise<Response> {
  return forward(request, (await context.params).path);
}

export const GET = handle;
export const POST = handle;
export const PATCH = handle;
export const PUT = handle;
export const DELETE = handle;
export const dynamic = "force-dynamic";
