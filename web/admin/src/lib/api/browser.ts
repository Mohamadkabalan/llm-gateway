"use client";
// The admin API from the browser: same-origin /admin/api/*, which the UI's route
// handler proxies. Every change carries the CSRF header the admin API requires.
import createClient, { type Middleware } from "openapi-fetch";

import type { paths } from "./schema";
import type { ErrorBody } from "./types";

const csrf: Middleware = {
  onRequest({ request }) {
    if (request.method !== "GET" && request.method !== "HEAD") {
      request.headers.set("x-switchboard-csrf", "1");
      if (!request.headers.has("content-type")) {
        request.headers.set("content-type", "application/json");
      }
    }
    return request;
  },
  onResponse({ response }) {
    if (response.status === 401 && window.location.pathname !== "/login") {
      // The session ended mid-page. This runs outside React (no router here), and a full
      // load to /login is what we want: it drops every cached view of admin data.
      // eslint-disable-next-line @next/next/no-location-assign-relative-destination
      window.location.assign("/login");
    }
    return response;
  },
};

export const api = createClient<paths>({ baseUrl: "" });
api.use(csrf);

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
    readonly code: string,
  ) {
    super(message);
  }
}

/** The data of a call, or an ``ApiError`` carrying the admin API's message. */
export async function unwrap<T>(
  call: Promise<{ data?: T; error?: ErrorBody | unknown; response: Response }>,
): Promise<T> {
  const { data, error, response } = await call;
  if (data !== undefined && response.ok) return data;
  const body = error as Partial<ErrorBody> | undefined;
  throw new ApiError(
    body?.error?.message ?? `Request failed (${response.status})`,
    response.status,
    body?.error?.code ?? "unknown",
  );
}
