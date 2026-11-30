import { describe, expect, it } from "vitest";

import { lineDiff, templateText, variablesIn } from "@/lib/diff";

describe("lineDiff", () => {
  it("marks unchanged, removed and added lines", () => {
    expect(lineDiff("a\nb\nc", "a\nB\nc\nd")).toEqual([
      { kind: "same", text: "a" },
      { kind: "del", text: "b" },
      { kind: "add", text: "B" },
      { kind: "same", text: "c" },
      { kind: "add", text: "d" },
    ]);
  });

  it("keeps every line of both sides, in order", () => {
    const before = "one\ntwo\nthree\nfour";
    const after = "zero\ntwo\nfour\nfive";
    const diff = lineDiff(before, after);
    expect(diff.filter((l) => l.kind !== "add").map((l) => l.text).join("\n")).toBe(before);
    expect(diff.filter((l) => l.kind !== "del").map((l) => l.text).join("\n")).toBe(after);
    expect(diff.filter((l) => l.kind === "same").map((l) => l.text)).toEqual(["two", "four"]);
  });

  it("finds no changes between equal texts", () => {
    expect(lineDiff("x\ny", "x\ny").every((l) => l.kind === "same")).toBe(true);
  });
});

describe("prompt text", () => {
  it("renders messages with role headers", () => {
    expect(
      templateText([
        { role: "system", content: "Be brief." },
        { role: "user", content: "{{q}}" },
      ]),
    ).toBe("## system\nBe brief.\n\n## user\n{{q}}");
  });

  it("finds variables the way the registry does", () => {
    expect(variablesIn("{{ b }} {{a}} {{a}} {{1x}} {single}")).toEqual(["a", "b"]);
  });
});
