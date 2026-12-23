import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { parse } from "yaml";
import { describe, expect, it } from "vitest";

import { describeError, problemFrom } from "../api/problem";
import { AppRoutes } from "../App";
import { json, mockFetch, renderWith, type Call } from "./harness";

const saved = { policy_id: "pol_01JFAKENEW0000000000000000", kind: "Role", name: "x", version: 1, content: {}, source_yaml: "kind: Role\n", policy_set_version: 2, updated_by: "usr", updated_at: "2026-12-21T06:00:00Z" };
const invalid = (message: string, code = "POLICY_INVALID") =>
  json({ status: 422, code, title: "Invalid", detail: message, errors: [{ pointer: "/spec", message }] }, 422);

function routes(extra: Record<string, (c: Call) => Response> = {}) {
  return mockFetch({
    "GET /v1/approvals": () => json({ items: [], next_cursor: null }),
    "GET /v1/kill-switch": () => json({ global_engaged: false, suspended_agents: [] }),
    "GET /v1/policies": () => json([{ ...saved, name: "developer" }]),
    "POST /v1/policies": () => json(saved, 201),
    ...extra,
  });
}
const posted = (calls: Call[]) => parse((calls.find((c) => c.method === "POST")?.body as { source_yaml: string }).source_yaml) as Record<string, unknown>;

describe("creating a role", () => {
  it("starts from the New role button, needs no YAML and saves a Role", async () => {
    const calls = routes();
    renderWith(<AppRoutes />, { path: "/policies" });
    await userEvent.click(await screen.findByRole("link", { name: "New role" }));
    expect(await screen.findByRole("heading", { name: "New role" })).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Name"), "Report Writer");
    await userEvent.click(screen.getByRole("button", { name: "Use report-writer" }));
    await userEvent.type(screen.getByLabelText(/What is it for/), "Writes the reports");
    await userEvent.click(screen.getByRole("checkbox", { name: "Edit files" }));
    await userEvent.selectOptions(screen.getByLabelText("Where?"), "Only these folders or files");
    await userEvent.type(screen.getByLabelText("Only these folders or files"), "reports/{Enter}notes/todo.txt");
    expect(screen.getByText("Edit files (only: reports/, notes/todo.txt)")).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText(/What changed/), "first role");
    await userEvent.click(screen.getByRole("button", { name: "Create role" }));
    await waitFor(() => expect(calls.some((c) => c.method === "POST")).toBe(true));
    expect(posted(calls)).toEqual({
      apiVersion: "reinly.dev/v1",
      kind: "Role",
      metadata: { name: "report-writer", description: "Writes the reports" },
      spec: { permissions: [{ verbs: ["modify"], resources: ["file:workspace:reports/**", "file:workspace:notes/todo.txt"] }] },
    });
  });

  it("fills the form from a template and asks before replacing work", async () => {
    routes();
    renderWith(<AppRoutes />, { path: "/policies/new?kind=role" });
    await userEvent.click(await screen.findByRole("button", { name: /Write only/ }));
    expect(screen.getByLabelText("Name")).toHaveValue("file-writer");
    expect(screen.getByRole("checkbox", { name: "Read files" })).not.toBeChecked();
    await userEvent.click(screen.getByRole("checkbox", { name: "Delete files" }));
    await userEvent.click(screen.getByRole("button", { name: /Read only/ }));
    expect(screen.getByLabelText("Name")).toHaveValue("file-writer");
    await userEvent.click(screen.getByRole("button", { name: "Replace it" }));
    expect(screen.getByLabelText("Name")).toHaveValue("file-reader");
  });

  it("can't be saved half finished or with a name that's taken", async () => {
    routes();
    renderWith(<AppRoutes />, { path: "/policies/new?kind=role" });
    await userEvent.type(await screen.findByLabelText(/What changed/), "note");
    expect(screen.getByRole("button", { name: "Create role" })).toBeDisabled();
    await userEvent.type(screen.getByLabelText("Name"), "developer");
    await userEvent.click(screen.getByRole("checkbox", { name: "Read files" }));
    expect(await screen.findByText(/A role called developer already exists/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Create role" })).toBeDisabled();
  });

  it("recognises a role pasted as YAML into a new policy", async () => {
    routes();
    renderWith(<AppRoutes />, { path: "/policies/new" });
    await userEvent.click(await screen.findByRole("button", { name: "YAML" }));
    const box = screen.getByLabelText("Policy YAML");
    await userEvent.clear(box);
    await userEvent.click(box);
    await userEvent.paste('kind: Role\nmetadata: {name: pasted}\nspec: {permissions: [{verbs: [read], resources: ["file:*:**"]}]}\n');
    expect(screen.getByRole("heading", { name: "New role" })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Form" }));
    expect(screen.getByLabelText("Name")).toHaveValue("pasted");
    expect(screen.getByRole("checkbox", { name: "Read files" })).toBeChecked();
  });
});

describe("why something was refused", () => {
  it("shows the server's reason when saving", async () => {
    routes({ "POST /v1/policies": () => invalid("x: unknown roles in scope: ghost") });
    renderWith(<AppRoutes />, { path: "/policies/new?kind=role" });
    await userEvent.click(await screen.findByRole("button", { name: /Read only/ }));
    await userEvent.type(screen.getByLabelText(/What changed/), "note");
    await userEvent.click(screen.getByRole("button", { name: "Create role" }));
    expect(await screen.findByText("x: unknown roles in scope: ghost")).toBeInTheDocument();
  });

  it("reads the field the API sends", async () => {
    expect(describeError(await problemFrom(invalid("unknown role write-only", "VALIDATION_ERROR")))).toBe("Check the form: unknown role write-only");
  });
});
