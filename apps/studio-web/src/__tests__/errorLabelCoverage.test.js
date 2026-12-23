// @vitest-environment node
import { readFileSync } from "node:fs";

import { describe, expect, it } from "vitest";

import { ERROR_CATEGORY_LABELS } from "../api/errorLabels";

// The backend enum is the only list of categories, so a new one cannot be forgotten here (#1043).
const source = readFileSync(
  new URL("../../../../packages/creator-service/creator_service/actionable_errors.py", import.meta.url),
  "utf8",
);
const body = source.split("class ErrorCategory(enum.Enum):")[1].split(/\n\n\n/)[0];
const categories = [...body.matchAll(/^ {4}(\w+) = "(\w+)"$/gm)].map((match) => match[2]);

describe("error category labels", () => {
  it("reads the backend categories", () => {
    expect(categories).toContain("INTERNAL");
    expect(categories).toHaveLength(body.trim().split("\n").length);
  });

  it.each(categories)("labels %s", (category) => {
    expect(ERROR_CATEGORY_LABELS[category]).toBeTruthy();
  });

  it("has no label for a category the backend does not have", () => {
    expect(Object.keys(ERROR_CATEGORY_LABELS).filter((name) => !categories.includes(name))).toEqual([]);
  });
});
