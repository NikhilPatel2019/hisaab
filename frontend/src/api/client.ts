/** Typed API client. Paths and shapes come from the backend's OpenAPI schema (`npm run gen:api`). */
import createClient, { type Middleware } from "openapi-fetch";

import { ApiError, CSRF_HEADERS } from "../api";
import type { components, paths } from "./schema";

export type S = components["schemas"];
export type Account = S["AccountOut"];
export type Txn = S["TxnOut"];
export type Category = S["CategoryOut"];
export type Dashboard = S["Dashboard"];
export type Mapping = S["Mapping"];
export type Preview = S["Preview"];
export type Doc = S["DocumentOut"];
export type DocDetail = S["DocumentDetail"];
export type DocStats = S["DocStats"];
export type DocKind = Doc["kind"];
export type UploadResult = S["UploadResult"];
export type Connector = S["ConnectorOut"];
export type PasswordState = S["PasswordState"];
export type Portfolio = S["Portfolio"];
export type HoldingRow = S["HoldingOut"];
export type Broker = S["BrokerOut"];
export type BrokerKind = S["BrokerKindOut"];
export type SyncStatus = S["SyncStatus"];
export type SyncRun = S["SyncRunOut"];
export type NeedItem = S["NeedItem"];
export type Statement = S["StatementOut"];
export type StatementDetail = S["StatementDetail"];
export type Dues = S["Dues"];
export type Rule = S["RuleOut"];
export type RuleIn = S["RuleIn"];
export type RuleTest = S["TestOut"];
export type ApplyOut = S["ApplyOut"];
export type UnsortedGroup = S["UnsortedGroup"];
export type Spending = S["Spending"];
export type SpendNode = S["SpendNode"];
export type Series = S["SeriesOut"];
export type RecurringList = S["RecurringList"];
export type Upcoming = S["Upcoming"];
export type UpcomingItem = S["UpcomingItem"];
export type Flag = S["Flag"];
export type CardDue = S["CardDue"];

const csrf: Middleware = {
  onRequest({ request }) {
    if (request.method !== "GET" && request.method !== "HEAD") {
      for (const [k, v] of Object.entries(CSRF_HEADERS)) request.headers.set(k, v);
    }
    return request;
  },
};

export const client = createClient<paths>({ baseUrl: "", credentials: "same-origin" });
client.use(csrf);

/** Turn an openapi-fetch result into data, or throw an ApiError with the server's message. */
export async function ok<T>(
  call: Promise<{ data?: T; error?: unknown; response: Response }>,
): Promise<T> {
  const { data, error, response } = await call;
  if (error !== undefined || !response.ok) {
    const detail = (error as { detail?: unknown } | undefined)?.detail;
    const message =
      typeof detail === "string"
        ? detail
        : Array.isArray(detail)
          ? "Some fields aren't valid."
          : response.statusText || "Something went wrong.";
    throw new ApiError(response.status, message);
  }
  return data as T;
}
