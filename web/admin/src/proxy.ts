// Sends visitors without a session cookie to /login. This is a convenience only: the
// admin API checks the session on every call (PLAN.md §11), so a forged cookie gets
// nothing but a redirect from the first data fetch.
import { NextResponse, type NextRequest } from "next/server";

const SESSION_COOKIE = "sb_admin_session";

export default function proxy(request: NextRequest) {
  if (request.cookies.has(SESSION_COOKIE)) return NextResponse.next();
  const login = new URL("/login", request.url);
  const next = request.nextUrl.pathname + request.nextUrl.search;
  if (next !== "/") login.searchParams.set("next", next);
  return NextResponse.redirect(login);
}

export const config = {
  // Everything but the login page, the API proxy, health checks and static assets.
  matcher: ["/((?!login|admin/api|healthz|_next/static|_next/image|favicon.ico).*)"],
};
