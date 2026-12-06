import { cleanup, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import "../src/i18n";
import { ConnectView } from "../src/views/connect/ConnectView";
import { renderWithTheme } from "./render";

let me: Record<string, unknown>;
vi.mock("../src/session/SessionProvider", () => ({
  useSessionContext: () => ({ session: { me, tenant: null }, selectTenant: vi.fn(), signOut: vi.fn() }),
}));

afterEach(cleanup);

/** The tenant chooser of a user whose tenant list is empty. */
function showEmpty(rights: { admin: boolean; create_tenants: string[] }) {
  me = { consumer: "someone", must_change: false, tenants: [], levels: {}, preferences: {}, ...rights };
  renderWithTheme(<ConnectView />);
}

const NO_ACCESS = "You have no access to a tenant yet. Ask an administrator, or the owner of a tenant.";

describe("the tenant chooser with no tenant to choose", () => {
  it("tells an admin there are none, not to ask an administrator", () => {
    showEmpty({ admin: true, create_tenants: ["*"] });
    expect(screen.getByText("There are no tenants. Create one to get started.")).toBeTruthy();
    expect(screen.queryByText(/administrator/)).toBeNull();
    expect(screen.getByRole("button", { name: "New tenant…" })).toBeTruthy();
  });

  it("offers to create one to a user who may create tenants", () => {
    showEmpty({ admin: false, create_tenants: ["team_*"] });
    expect(
      screen.getByText("You have no access to a tenant yet. Create one, or ask the owner of a tenant."),
    ).toBeTruthy();
    expect(screen.getByRole("button", { name: "New tenant…" })).toBeTruthy();
  });

  it("sends a user with no right to an administrator", () => {
    showEmpty({ admin: false, create_tenants: [] });
    expect(screen.getByText(NO_ACCESS)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "New tenant…" })).toBeNull();
  });
});
