import { describe, it, expect } from "vitest";
import { ERROR_CATEGORY_LABELS, categoryLabel } from "../api/errorLabels";

describe("SF-78 error category labels", () => {
  it("categoryLabel returns the mapped label", () => {
    expect(categoryLabel("UNAVAILABLE")).toBe(ERROR_CATEGORY_LABELS.UNAVAILABLE);
  });

  it("categoryLabel falls back to a safe label for unknown categories", () => {
    expect(categoryLabel("SOMETHING_NEW")).toBeTruthy();
    expect(categoryLabel(undefined)).toBeTruthy();
  });
});
