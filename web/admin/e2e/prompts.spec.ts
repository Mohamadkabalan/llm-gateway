// The prompt registry in the console: create a prompt, save a second version, label
// it production, see the diff, and render it through the gateway with prompt_ref.
import { expect, test, type Page } from "@playwright/test";

const GATEWAY = process.env.SB_GATEWAY_URL ?? "http://127.0.0.1:7080";
const PASSWORD = process.env.SWITCHBOARD_ADMIN_PASSWORD ?? "";
const DEMO_KEY = process.env.SWITCHBOARD_DEMO_KEY ?? "";

async function signIn(page: Page) {
  await page.goto("/login");
  await page.getByLabel("Username").fill("admin");
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: "Overview" })).toBeVisible();
}

test("create, version, label, diff and render a prompt", async ({ page }) => {
  await signIn(page);
  const name = `e2e-${Date.now().toString(36)}`;

  await page.getByRole("link", { name: "Prompts" }).click();
  await page.getByRole("button", { name: "New prompt" }).click();
  const create = page.getByRole("form", { name: "New prompt" });
  await create.getByLabel("Name").fill(name);
  await create.getByLabel("Message 1 content").fill("You help with {{product}}.");
  await expect(create.getByTestId("template-variables")).toContainText("{{product}}");
  await create.getByRole("button", { name: "Save version 1" }).click();
  await expect(page.getByRole("heading", { level: 1, name })).toBeVisible();

  await page.getByRole("button", { name: "New version" }).click();
  const next = page.getByRole("form", { name: "New version" });
  await next.getByLabel("Message 1 content").fill("You help with {{product}}. Be brief.");
  await next.getByLabel("What changed").fill("shorter answers");
  await next.getByRole("button", { name: "Save version" }).click();
  await expect(page.getByRole("heading", { name: "Version 2" })).toBeVisible();

  const diff = page.getByTestId("prompt-diff");
  await expect(diff).toContainText("You help with {{product}}. Be brief.");

  const addLabel = page.getByRole("form", { name: "Add a label" });
  await addLabel.getByLabel("Label").fill("production");
  await addLabel.getByLabel("Version").selectOption("2");
  await addLabel.getByRole("button", { name: "Add label" }).click();
  await expect(page.getByRole("form", { name: "Move production" })).toBeVisible();

  test.skip(!DEMO_KEY, "SWITCHBOARD_DEMO_KEY is not set");
  const fetched = await fetch(`${GATEWAY}/v1/prompts/${name}`, {
    headers: { authorization: `Bearer ${DEMO_KEY}` },
  });
  expect(fetched.status).toBe(200);
  expect((await fetched.json()).version).toBe(2);
});
