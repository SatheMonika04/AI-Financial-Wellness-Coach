import { fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { apiClient } from "@/services/apiClient";
import { FinancialChatWidget } from "./FinancialChatWidget";

describe("FinancialChatWidget", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("renders assistant Markdown as bold text and structured lists", async () => {
    Object.defineProperty(HTMLElement.prototype, "scrollIntoView", {
      configurable: true,
      value: vi.fn(),
    });
    vi.spyOn(apiClient, "post").mockResolvedValue({
      reply: "**SIP** is a method of investing.\n\n* Discipline\n* Affordability",
      period: "this_month",
      has_data: false,
    });

    render(<FinancialChatWidget />);
    fireEvent.click(screen.getByRole("button", { name: "Open financial assistant" }));
    fireEvent.change(screen.getByRole("textbox", { name: "Message MoneyMind" }), {
      target: { value: "Explain SIP" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Send message" }));

    const strong = await screen.findByText("SIP");
    expect(strong.tagName).toBe("STRONG");

    const list = screen.getByRole("list");
    expect(within(list).getAllByRole("listitem")).toHaveLength(2);
  });
});
