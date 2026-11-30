// Response and request bodies of the admin API, generated from its OpenAPI schema
// (openapi.json → schema.d.ts; `pnpm types`). Never edit schema.d.ts by hand.
import type { components } from "./schema";

type S = components["schemas"];

export type Team = S["Team"];
export type TeamCreate = S["TeamCreate"];
export type Key = S["Key"];
export type KeyCreate = S["KeyCreate"];
export type CreatedKey = S["CreatedKey"];
export type LimitsPatch = S["LimitsPatch"];
export type Overview = S["Overview"];
export type DailySpend = S["DailySpend"];
export type Latency = S["Latency"];
export type UsageRow = S["UsageRow"];
export type UsagePage = S["UsagePage"];
export type RoutingView = S["RoutingView"];
export type BreakerView = S["BreakerView"];
export type AuditEntry = S["AuditEntry"];
export type UiConfig = S["UiConfig"];
export type Me = S["Me"];
export type ErrorBody = S["ErrorBody"];
