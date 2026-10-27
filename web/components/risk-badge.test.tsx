import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { RiskBadge } from "./risk-badge";

describe("RiskBadge", () => {
  it("always shows a text label (colour is never the only signal)", () => {
    render(<RiskBadge risk="HIGH" />);
    expect(screen.getByText("High")).toBeInTheDocument();
  });
  it("treats unknown values as Unknown", () => {
    render(<RiskBadge risk={null} />);
    expect(screen.getByText("Unknown")).toBeInTheDocument();
  });
});