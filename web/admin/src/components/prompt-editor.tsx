"use client";

import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Select } from "@/components/ui/field";
import { variablesIn } from "@/lib/diff";

export type Message = { role: "system" | "developer" | "user" | "assistant"; content: string };

const ROLES: Message["role"][] = ["system", "developer", "user", "assistant"];

/** Edits a list of template messages; reports the variables they use as you type. */
export function PromptEditor({ value, onChange }: { value: Message[]; onChange: (next: Message[]) => void }) {
  const [focused, setFocused] = useState<number | null>(null);
  const variables = variablesIn(value.map((m) => m.content).join("\n"));
  const update = (index: number, patch: Partial<Message>) =>
    onChange(value.map((m, i) => (i === index ? { ...m, ...patch } : m)));

  return (
    <div className="space-y-3">
      {value.map((message, index) => (
        <div key={index} className={`rounded-md border ${focused === index ? "border-accent" : "border-border"}`}>
          <div className="flex items-center gap-2 border-b border-border px-3 py-2">
            <Select
              aria-label={`Message ${index + 1} role`}
              value={message.role}
              onChange={(e) => update(index, { role: e.target.value as Message["role"] })}
              className="h-8 w-36"
            >
              {ROLES.map((role) => (
                <option key={role} value={role}>{role}</option>
              ))}
            </Select>
            <span className="flex-1" />
            {value.length > 1 ? (
              <Button variant="ghost" size="sm" onClick={() => onChange(value.filter((_, i) => i !== index))}>
                Remove
              </Button>
            ) : null}
          </div>
          <textarea
            aria-label={`Message ${index + 1} content`}
            value={message.content}
            onChange={(e) => update(index, { content: e.target.value })}
            onFocus={() => setFocused(index)}
            onBlur={() => setFocused(null)}
            rows={Math.min(14, Math.max(3, message.content.split("\n").length + 1))}
            className="block w-full resize-y bg-transparent px-3 py-2 font-mono text-sm focus:outline-none"
            placeholder="Text with {{variables}}"
            required
          />
        </div>
      ))}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <Button variant="secondary" size="sm" onClick={() => onChange([...value, { role: "user", content: "" }])}>
          Add message
        </Button>
        <p className="text-xs text-muted" data-testid="template-variables">
          Variables: {variables.length ? variables.map((v) => `{{${v}}}`).join(", ") : "none"}
        </p>
      </div>
    </div>
  );
}
