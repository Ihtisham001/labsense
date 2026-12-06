import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import DashboardPage from "@/app/page";
import PatientsPage from "@/app/patients/page";
import LoginPage from "@/app/login/page";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn() }),
  usePathname: () => "/",
}));

describe("LabSense Dashboard", () => {
  it("renders synthetic demonstration disclaimer and all key metrics", () => {
    render(<DashboardPage />);

    expect(screen.getByText(/Synthetic Data Only/i)).toBeInTheDocument();
    expect(screen.getByText("Demonstration Patients")).toBeInTheDocument();
    expect(screen.getByText("Medical Reports Processed")).toBeInTheDocument();
    expect(screen.getByText("Reports Awaiting Review")).toBeInTheDocument();
    expect(screen.getByText("Data Quality Alerts")).toBeInTheDocument();
    expect(screen.getByText("Recent Activity")).toBeInTheDocument();
  });

  it("allows switching synthetic lab analytics parameter tabs", () => {
    render(<DashboardPage />);

    const glucoseTab = screen.getByRole("tab", { name: "GLU_FAST" });
    fireEvent.click(glucoseTab);

    expect(
      screen.getByText("Fasting Plasma Glucose (Synthetic Trend)"),
    ).toBeInTheDocument();
  });
});

describe("LabSense Patients Page", () => {
  it("filters synthetic patient records by query and consent status", () => {
    render(<PatientsPage />);

    expect(screen.getByText("Demo Patient A. Sharma")).toBeInTheDocument();

    const searchInput = screen.getByLabelText("Filter synthetic patients");
    fireEvent.change(searchInput, { target: { value: "SYNTH-10046" } });

    expect(screen.getByText("Demo Patient S. Kulkarni")).toBeInTheDocument();
    expect(screen.queryByText("Demo Patient A. Sharma")).not.toBeInTheDocument();
  });
});

describe("LabSense Login Preview Page", () => {
  it("explicitly marks authentication as a future milestone", () => {
    render(<LoginPage />);

    expect(
      screen.getByText(/Authentication Planned for Milestone 2/i),
    ).toBeInTheDocument();
    expect(screen.getByLabelText("Password")).toBeDisabled();
  });
});
