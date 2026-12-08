import { lazy, Suspense, type ReactNode } from "react";
import { Navigate, Route, Routes, useLocation } from "react-router-dom";
import { useAuth } from "@/lib/auth/AuthContext";
import { Skeleton } from "@/components/ui/Layout";
import { AppShell } from "./AppShell";
import { reloadIfOutdated } from "@/lib/version";
import { Guard, NotFoundPage } from "./Guard";
import { EnrollPage, ForgotPage, LoginPage, NEXT_KEY, ResetPage } from "@/features/auth/pages";

// A page chunk from an older build is gone after a rebuild: reload once onto the new build instead of failing.
const L = (f: () => Promise<Record<string, any>>, name: string) => lazy(() => f().then((m) => ({ default: m[name] }), async (e) => {
  if (await reloadIfOutdated()) return new Promise<never>(() => {});
  throw e;
}));

import { ErrorBoundary } from "./ErrorBoundary";

const home = () => import("@/features/home/pages");
const rep = () => import("@/features/reporting/pages");
const pay = () => import("@/features/payments/pages");
const wiz = () => import("@/features/payments/NewPayment");
const pp = () => import("@/features/positivepay/pages");
const sft = () => import("@/features/sft/pages");
const map = () => import("@/features/mapping/pages");
const studio = () => import("@/features/mapping/Studio");
const adm = () => import("@/features/admin/pages");
const bank = () => import("@/bank/pages");
const set = () => import("@/features/settings/pages");
const ops = () => import("@/features/ops/pages");
const cfg = () => import("@/features/config/pages");
const pyb = () => import("@/features/payables/pages");
const ops2 = () => import("@/features/ops/v2");
const tr = () => import("@/features/transition/pages");
const asst = () => import("@/features/assistant/pages");
const swp = () => import("@/features/switch/pages");
const guides = () => import("@/features/guides/pages");

const P = {
  History: L(home, "HistoryPage"), Dashboard: L(home, "DashboardPage"), Approvals: L(home, "ApprovalsPage"),
  Balances: L(rep, "BalancesPage"), Transactions: L(rep, "TransactionsPage"), Reports: L(rep, "ReportsPage"), Builder: L(rep, "BuilderPage"),
  Saved: L(rep, "SavedReportsPage"), Groups: L(rep, "GroupsPage"), Ask: L(rep, "AskPage"),
  Payments: L(pay, "PaymentsPage"), PaymentDetail: L(pay, "PaymentDetailPage"), NewPayment: L(wiz, "NewPaymentPage"), Imports: L(pay, "ImportsPage"),
  ImportDetail: L(pay, "ImportDetailPage"), Templates: L(pay, "TemplatesPage"), Beneficiaries: L(pay, "BeneficiariesPage"), CompanyMaps: L(pay, "CompanyMapsPage"),
  PpIssues: L(pp, "IssuesPage"), PpExceptions: L(pp, "ExceptionsPage"),
  SftSend: L(sft, "SendPage"), SftReceived: L(sft, "ReceivedPage"), SftTransfers: L(sft, "TransfersPage"), SftTransfer: L(sft, "TransferDetailPage"),
  Profiles: L(map, "ProfilesPage"), Studio: L(studio, "StudioPage"), Run: L(map, "RunPage"), Lookups: L(map, "LookupsPage"),
  Users: L(adm, "UsersPage"), UserEdit: L(adm, "UserEditPage"), UserApprovals: L(adm, "UserApprovalsPage"), Roles: L(adm, "RolesPage"),
  Limits: L(adm, "LimitsPage"), Company: L(adm, "CompanyPage"),
  Companies: L(bank, "CompaniesPage"), CompanyDetail: L(bank, "CompanyDetailPage"), Onboard: L(bank, "OnboardPage"), BankUsers: L(bank, "BankUsersPage"),
  Announcements: L(bank, "AnnouncementsPage"),
  Profile: L(set, "ProfilePage"), Subscriptions: L(set, "SubscriptionsPage"), Vault: L(set, "VaultPage"), Devices: L(set, "DevicesPage"),
  Audit: L(ops, "AuditPage"), ChannelAudit: L(ops, "ChannelAuditPage"), FileLoads: L(ops, "FileLoadsPage"), Jobs: L(ops, "JobsPage"),
  Tokens: L(ops, "TokensPage"), Undeliverable: L(ops, "UndeliverablePage"), OpsUpload: L(ops, "OpsUploadPage"),
  Config: L(cfg, "ConfigPage"), ConfigTable: L(cfg, "ConfigTablePage"),
  PFiles: L(pyb, "FilesPage"), PFile: L(pyb, "FileDetailPage"), PAcks: L(pyb, "AcksPage"), Routing: L(pyb, "RoutingPage"),
  Outbound: L(ops2, "OutboundPage"), Messages: L(ops2, "MessagesPage"), Transports: L(ops2, "TransportsPage"), WireEod: L(ops2, "WireEodPage"),
  Unmatched: L(ops2, "UnmatchedAcksPage"),
  Cockpit: L(tr, "CockpitPage"), Case: L(tr, "CaseDetailPage"), ShadowRun: L(tr, "RunDetailPage"), Moving: L(tr, "MovingPage"), Assistant: L(asst, "AssistantPage"), Switch: L(swp, "SwitchPage"), Guides: L(guides, "GuidesPage"), Guide: L(guides, "GuidePage"),
};

function RequireAuth({ children }: { children: ReactNode }) {
  const { me, loading } = useAuth();
  const loc = useLocation();
  if (loading) return <div className="p-6"><Skeleton rows={4} /></div>;
  if (!me) {
    sessionStorage.setItem(NEXT_KEY, loc.pathname + loc.search);
    return <Navigate to="/login" replace />;
  }
  return <AppShell><ErrorBoundary resetKey={loc.pathname}><Suspense fallback={<Skeleton rows={6} />}><Guard>{children}</Guard></Suspense></ErrorBoundary></AppShell>;
}

const routes: [string, ReactNode][] = [
  ["/history", <P.History />], ["/dashboard", <P.Dashboard />], ["/approvals", <P.Approvals />],
  ["/reporting/balances", <P.Balances />], ["/reporting/transactions", <P.Transactions />], ["/reporting/reports", <P.Reports />],
  ["/reporting/builder", <P.Builder />], ["/reporting/saved", <P.Saved />], ["/reporting/groups", <P.Groups />], ["/reporting/ask", <P.Ask />],
  ["/payments", <P.Payments />], ["/payments/new", <P.NewPayment />], ["/payments/imports", <P.Imports />], ["/payments/imports/:id", <P.ImportDetail />],
  ["/payments/templates", <P.Templates />], ["/payments/beneficiaries", <P.Beneficiaries />], ["/payments/company-maps", <P.CompanyMaps />],
  ["/payments/:id", <P.PaymentDetail />],
  ["/positive-pay/issues", <P.PpIssues />], ["/positive-pay/exceptions", <P.PpExceptions />],
  ["/sft/send", <P.SftSend />], ["/sft/received", <P.SftReceived />], ["/sft/transfers", <P.SftTransfers />], ["/sft/transfers/:id", <P.SftTransfer />],
  ["/mapping/profiles", <P.Profiles />], ["/mapping/profiles/new", <P.Studio />], ["/mapping/profiles/:id", <P.Studio />], ["/mapping/runs/:id", <P.Run />],
  ["/mapping/lookups", <P.Lookups />],
  ["/admin/users", <P.Users />], ["/admin/users/new", <P.UserEdit />], ["/admin/users/:id", <P.UserEdit />], ["/admin/user-approvals", <P.UserApprovals />],
  ["/admin/roles", <P.Roles />], ["/admin/limits", <P.Limits />], ["/admin/company", <P.Company />],
  ["/companies", <P.Companies />], ["/companies/onboard", <P.Onboard />], ["/companies/:id", <P.CompanyDetail />], ["/bank-users", <P.BankUsers />],
  ["/announcements", <P.Announcements />],
  ["/settings/profile", <P.Profile />], ["/settings/subscriptions", <P.Subscriptions />], ["/settings/vault", <P.Vault />], ["/settings/devices", <P.Devices />],
  ["/ops/audit", <P.Audit />], ["/ops/channel-audit", <P.ChannelAudit />], ["/ops/file-loads", <P.FileLoads />], ["/ops/jobs", <P.Jobs />],
  ["/ops/tokens", <P.Tokens />], ["/ops/undeliverable", <P.Undeliverable />], ["/ops/upload", <P.OpsUpload />],
  ["/config", <P.Config />], ["/config/routing", <P.Routing />], ["/config/:table", <P.ConfigTable />],
  ["/payables/files", <P.PFiles />], ["/payables/files/:id", <P.PFile />], ["/payables/acks", <P.PAcks />],
  ["/ops/outbound", <P.Outbound />], ["/ops/messages", <P.Messages />], ["/ops/transports", <P.Transports />], ["/ops/wire-eod", <P.WireEod />],
  ["/ops/unmatched-acks", <P.Unmatched />],
  ["/transition", <P.Cockpit />], ["/transition/:id", <P.Case />], ["/transition/:id/runs/:rid", <P.ShadowRun />], ["/moving", <P.Moving />], ["/switch", <P.Switch />], ["/assistant", <P.Assistant />], ["/guides", <P.Guides />], ["/guides/:slug", <P.Guide />],
];

export function AppRoutes() {
  return (
    <Routes>
      <Route path="/login" element={<LoginPage />} />
      <Route path="/forgot-password" element={<ForgotPage />} />
      <Route path="/reset-password" element={<ResetPage />} />
      <Route path="/enroll" element={<EnrollPage />} />
      <Route path="/" element={<Navigate to="/history" replace />} />
      {routes.map(([path, el]) => <Route key={path} path={path} element={<RequireAuth>{el}</RequireAuth>} />)}
      <Route path="*" element={<RequireAuth><NotFoundPage /></RequireAuth>} />
    </Routes>
  );
}
