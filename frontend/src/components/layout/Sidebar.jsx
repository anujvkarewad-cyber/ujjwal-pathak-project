import React, { useEffect, useState } from "react";
import { NavLink } from "react-router-dom";
import { getToken } from "../../api/backendClient";
import {
  LayoutDashboard,
  MessageSquare,
  Users,
  ClipboardCheck,
  UsersRound,
  Settings,
  GraduationCap,
  Sparkles,
  ListChecks,
  Grid3X3,
  BookOpenCheck,
  Layers,
  FlaskConical,
  PackageCheck,
  History,
  BarChart3,
  UserSearch,
  GitCompareArrows,
  School,
  Table2,
  UserX,
  TrendingUp,
  CheckSquare,
  Inbox,
  CalendarRange,
  PowerOff,
  Zap,
  ShieldCheck,
} from "lucide-react";
import { cn } from "@/utils/format";

// Cohort tools live inside Batch → Group. Do not duplicate them globally.
const NAV = [
  {
    to: "/",
    label: "Dashboard",
    icon: LayoutDashboard,
    testid: "nav-dashboard",
  },
  {
    to: "/batches",
    label: "Batches & groups",
    icon: Users,
    testid: "nav-batches",
  },
  {
    to: "/tests",
    label: "Tests",
    icon: ClipboardCheck,
    testid: "nav-tests",
  },
  {
    to: "/students",
    label: "Students",
    icon: UsersRound,
    testid: "nav-students",
  },
  {
    to: "/target-plans",
    label: "Target Plans",
    icon: CalendarRange,
    testid: "nav-target-plans",
  },
  {
    to: "/access-off-students",
    label: "Access OFF Students",
    icon: PowerOff,
    testid: "nav-access-off-students",
  },
  {
    to: "/exemptions",
    label: "Exemptions",
    icon: ShieldCheck,
    testid: "nav-exemptions",
  },
  {
    to: "/messages",
    label: "Messages",
    icon: MessageSquare,
    testid: "nav-messages",
    showUnread: true,
  },
  {
    to: "/notes-inbox",
    label: "Notes Inbox",
    icon: Inbox,
    testid: "nav-notes-inbox",
  },
  {
    to: "/daily-live-quiz",
    label: "Daily Live Quiz",
    icon: Zap,
    testid: "nav-daily-live-quiz",
  },
  {
    to: "/sheet-sources",
    label: "Sheet Sources",
    icon: Table2,
    testid: "nav-sheet-sources",
  },
  {
    to: "/settings",
    label: "Settings",
    icon: Settings,
    testid: "nav-settings",
  },
];

// NEW — AI Content review & publishing center (additive; existing nav untouched)
const AI_CONTENT_NAV = [
  {
    to: "/ai-content/queue",
    label: "Review Queue",
    icon: ListChecks,
    testid: "nav-ai-queue",
  },
  {
    to: "/ai-content/coverage",
    label: "Chapter Coverage",
    icon: Grid3X3,
    testid: "nav-ai-coverage",
  },
  {
    to: "/ai-content/questions",
    label: "Question Review",
    icon: BookOpenCheck,
    testid: "nav-ai-questions",
  },
  {
    to: "/ai-content/scenarios",
    label: "Scenario Review",
    icon: Layers,
    testid: "nav-ai-scenarios",
  },
  {
    to: "/ai-content/references",
    label: "Calibration References",
    icon: FlaskConical,
    testid: "nav-ai-references",
  },
  {
    to: "/ai-content/releases",
    label: "Approved Releases",
    icon: PackageCheck,
    testid: "nav-ai-releases",
  },
  {
    to: "/ai-content/audit",
    label: "Audit History",
    icon: History,
    testid: "nav-ai-audit",
  },
];

// NEW — student analytics (additive)
const ANALYTICS_NAV = [
  {
    to: "/analytics",
    label: "All Students Overview",
    icon: BarChart3,
    testid: "nav-an-overview",
  },
  {
    to: "/analytics/students",
    label: "Student Profile Analysis",
    icon: UserSearch,
    testid: "nav-an-students",
  },
  {
    to: "/analytics/groups",
    label: "Group I / Group II",
    icon: GitCompareArrows,
    testid: "nav-an-groups",
  },
  {
    to: "/analytics/subjects",
    label: "Subject Analysis",
    icon: School,
    testid: "nav-an-subjects",
  },
  {
    to: "/analytics/heatmap",
    label: "Chapter Heatmap",
    icon: Table2,
    testid: "nav-an-heatmap",
  },
  {
    to: "/analytics/weak",
    label: "Weak & At-Risk",
    icon: UserX,
    testid: "nav-an-weak",
  },
  {
    to: "/analytics/improvement",
    label: "Improvement Tracking",
    icon: TrendingUp,
    testid: "nav-an-improvement",
  },
  {
    to: "/analytics/followups",
    label: "Follow-up Actions",
    icon: CheckSquare,
    testid: "nav-an-followups",
  },
];

export default function Sidebar({ open, onClose }) {
  const [unreadMessagesCount, setUnreadMessagesCount] = useState(0);

  useEffect(() => {
    let active = true;
    const fetchUnread = async () => {
      try {
        const token = getToken();
        const resp = await fetch("/api/messages/inbox", {
          credentials: "include",
          headers: token ? { Authorization: `Bearer ${token}` } : {},
        });
        if (!resp.ok) return;
        const data = await resp.json();
        const list = data?.threads || [];
        const total = list.reduce((sum, t) => sum + (Number(t.unreadCount) || 0), 0);
        if (active) setUnreadMessagesCount(total);
      } catch {
        // ignore
      }
    };
    fetchUnread();
    const id = setInterval(fetchUnread, 30000);
    return () => {
      active = false;
      clearInterval(id);
    };
  }, []);

  return (
    <>
      {open && (
        <div
          onClick={onClose}
          className="lg:hidden fixed inset-0 bg-slate-900/40 backdrop-blur-sm z-30"
          data-testid="sidebar-backdrop"
        />
      )}
      <aside
        data-testid="sidebar"
        className={cn(
          "fixed lg:static inset-y-0 left-0 z-40 w-72 flex-shrink-0 border-r border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 flex flex-col transform transition-transform duration-200",
          open ? "translate-x-0" : "-translate-x-full lg:translate-x-0",
        )}
      >
        <div className="h-16 flex items-center gap-3 px-6 border-b border-slate-200 dark:border-slate-800">
          <div className="w-9 h-9 rounded-xl bg-[#2563EB] flex items-center justify-center shadow-sm shadow-blue-500/20">
            <GraduationCap className="w-5 h-5 text-white" strokeWidth={2.2} />
          </div>
          <div className="leading-tight">
            <div className="font-heading font-bold text-[15px] text-slate-900 dark:text-white">
              Ujjwal Pathak
            </div>
            <div className="text-[11px] uppercase tracking-[0.18em] text-slate-500 dark:text-slate-400">
              Mentorship
            </div>
          </div>
        </div>

        <nav className="flex-1 overflow-y-auto px-3 py-5 space-y-1">
          {[
            { title: "Main", items: NAV },
            {
              title: "Global content administration",
              items: AI_CONTENT_NAV,
              icon: Sparkles,
              collapsed: true,
            },
            {
              title: "Global analytics",
              items: ANALYTICS_NAV,
              collapsed: true,
            },
          ].map(({ title, items, icon: GroupIcon, collapsed }) => (
            <details
              key={title}
              open={collapsed ? undefined : true}
              className="group"
            >
              <summary
                className={`${collapsed ? "cursor-pointer" : "hidden"} px-3 pt-3 pb-2 text-[10px] uppercase tracking-[0.22em] font-semibold text-slate-400 dark:text-slate-500`}
              >
                {title}
              </summary>
              <div
                className={`${collapsed ? "hidden" : ""} px-3 pt-3 pb-2 text-[10px] uppercase tracking-[0.22em] font-semibold text-slate-400 dark:text-slate-500 flex items-center gap-1.5`}
              >
                {GroupIcon && <GroupIcon className="w-3 h-3" />}
                {title}
              </div>
              {items.map(({ to, label, icon: Icon, testid, showUnread }) => (
                <NavLink
                  key={to}
                  to={to}
                  end={to === "/"}
                  onClick={onClose}
                  data-testid={testid}
                  className={({ isActive }) =>
                    cn(
                      "flex items-center gap-3 px-3 py-2.5 rounded-lg text-sm font-medium",
                      "transition-colors duration-150",
                      isActive
                        ? "bg-[#2563EB] text-white shadow-sm shadow-blue-500/25"
                        : "text-slate-700 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800/60 hover:text-slate-900 dark:hover:text-white",
                    )
                  }
                >
                  <Icon className="w-[18px] h-[18px]" strokeWidth={2} />
                  <span className="flex-1">{label}</span>
                  {showUnread && unreadMessagesCount > 0 && (
                    <span className="px-1.5 py-0.5 text-[10px] font-bold rounded-full bg-rose-600 text-white">
                      {unreadMessagesCount}
                    </span>
                  )}
                </NavLink>
              ))}
            </details>
          ))}
        </nav>

        <div className="border-t border-slate-200 dark:border-slate-800 p-4">
          <div className="flex items-center gap-3 px-2">
            <img
              src="https://images.unsplash.com/photo-1589386417686-0d34b5903d23?crop=entropy&cs=srgb&fm=jpg&q=85&w=200"
              alt="Ujjwal Pathak"
              className="w-10 h-10 rounded-full object-cover ring-2 ring-slate-100 dark:ring-slate-800"
            />
            <div className="min-w-0">
              <div className="font-semibold text-sm text-slate-900 dark:text-white truncate">
                Ujjwal Pathak
              </div>
              <div className="text-xs text-slate-500 dark:text-slate-400 truncate">
                Mentor · CA
              </div>
            </div>
          </div>
        </div>
      </aside>
    </>
  );
}
