// Phase 6 acceptance (PLAN.md §13): sign in → create a key → its secret is shown once →
// the key works on the gateway → revoke it → the gateway rejects it. Against the
// running stack (`make up`, then `make test-e2e`).
import { expect, test, type Page } from "@playwright/test";

const GATEWAY = process.env.SB_GATEWAY_URL ?? "http://127.0.0.1:7080";
const PASSWORD = process.env.SWITCHBOARD_ADMIN_PASSWORD ?? "";

async function signIn(page: Page) {
  await page.goto("/");
  await expect(page).toHaveURL(/\/login/);
  await page.getByLabel("Username").fill("admin");
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: "Overview" })).toBeVisible();
}

async function chat(secret: string): Promise<number> {
  const response = await fetch(`${GATEWAY}/v1/chat/completions`, {
    method: "POST",
    headers: { authorization: `Bearer ${secret}`, "content-type": "application/json" },
    body: JSON.stringify({ model: "fake", messages: [{ role: "user", content: "hello from e2e" }] }),
  });
  return response.status;
}

test.beforeAll(() => {
  if (!PASSWORD) throw new Error("set SWITCHBOARD_ADMIN_PASSWORD (make test-e2e reads it from .env)");
});

test("create a key, see its secret once, use it, revoke it", async ({ page }) => {
  await signIn(page);
  const name = `e2e-${Date.now().toString(36)}`;

  await page.getByRole("link", { name: "Keys" }).click();
  await page.getByRole("button", { name: "New key" }).click();
  const form = page.getByRole("form", { name: "New key" });
  await form.getByLabel("Team").selectOption({ label: "demo" });
  await form.getByLabel("Name").fill(name);
  await form.getByLabel("Requests / minute").fill("100");
  await form.getByRole("button", { name: "Create key" }).click();

  const secretBox = page.getByTestId("new-key-secret");
  await expect(secretBox).toHaveText(/^sb_live_\w+$/);
  const secret = (await secretBox.textContent())!.trim();
  expect(await chat(secret)).toBe(200);

  await page.getByRole("button", { name: "I have stored it" }).click();
  await expect(secretBox).toHaveCount(0);
  await page.reload();
  await expect(page.getByTestId(`key-row-${name}`)).toBeVisible();
  expect(await page.content()).not.toContain(secret);

  const row = page.getByTestId(`key-row-${name}`);
  await row.getByRole("button", { name: `Revoke ${name}` }).click();
  await row.getByRole("button", { name: `Confirm revoking ${name}` }).click();
  await expect(row.getByText("revoked", { exact: true })).toBeVisible();
  await expect.poll(() => chat(secret), { timeout: 2_000 }).toBe(401);
});

test("every page renders for a signed-in admin", async ({ page }) => {
  await signIn(page);
  for (const [link, heading] of [
    ["Teams", "Teams and budgets"],
    ["Keys", "API keys"],
    ["Usage", "Usage"],
    ["Audit log", "Audit log"],
    ["Overview", "Overview"],
    ["Routing", "Routing"],
  ] as const) {
    await page.getByRole("link", { name: link, exact: true }).click();
    await expect(page.getByRole("heading", { level: 1, name: heading })).toBeVisible();
  }
  // live breaker states, fetched in the browser through the same-origin proxy
  await expect(page.getByTestId("breaker-fake/fake-chat")).toBeVisible();
});

test("signing out ends the session", async ({ page }) => {
  await signIn(page);
  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page).toHaveURL(/\/login/);
  await page.goto("/keys");
  await expect(page).toHaveURL(/\/login\?next=%2Fkeys/);
});

test("a wrong password is refused", async ({ page }) => {
  await page.goto("/login");
  await page.getByLabel("Username").fill("admin");
  await page.getByLabel("Password").fill("definitely-not-the-password");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("main").getByRole("alert")).toHaveText("Wrong username or password.");
});
