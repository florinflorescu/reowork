import { render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { GmailStatus } from "./GmailStatus";

afterEach(() => vi.unstubAllGlobals());

it("shows intake failures and the explicit deletion mode", async () => {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(JSON.stringify({
    enabled: true, label: "CameraUploads", state: "error", permanent_delete: true,
    error: "Gmail is not authorized", messages: { processed: 2, deleted: 1, failed: 1 },
  }))));
  render(<GmailStatus />);
  expect(await screen.findByText("Gmail · CameraUploads")).toBeInTheDocument();
  expect(screen.getByText(/Permanent deletion ON/)).toBeInTheDocument();
  expect(screen.getByRole("alert")).toHaveTextContent("Gmail is not authorized");
});

it("does not imply a disabled intake is connected", async () => {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(JSON.stringify({ enabled: false }))));
  const { container } = render(<GmailStatus />);
  expect(container).toBeEmptyDOMElement();
});
