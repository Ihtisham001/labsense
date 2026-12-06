import { Badge } from "@/components/ui/Badge";
import { Card } from "@/components/ui/Card";
import type { RecentActivityItem } from "@/types/labsense";

interface RecentActivityListProps {
  items: RecentActivityItem[];
}

function mapStatusVariant(status: RecentActivityItem["status"]) {
  switch (status) {
    case "Verified":
      return "normal" as const;
    case "Awaiting Review":
      return "warning" as const;
    case "Alert":
      return "alert" as const;
  }
}

export function RecentActivityList({ items }: RecentActivityListProps) {
  return (
    <Card className="p-5">
      <div className="flex items-center justify-between border-b border-slate-100 pb-4">
        <div>
          <h2 className="text-base font-semibold text-slate-900">Recent Activity</h2>
          <p className="mt-0.5 text-xs text-slate-500">
            Simulated audit &amp; quality-assurance events
          </p>
        </div>
        <Badge variant="neutral">Synthetic Log</Badge>
      </div>

      <ul className="divide-y divide-slate-100">
        {items.map((item) => (
          <li key={item.id} className="flex flex-col gap-2 py-3.5 sm:flex-row sm:items-start sm:justify-between">
            <div className="space-y-0.5">
              <p className="text-sm font-medium text-slate-900">{item.action}</p>
              <p className="text-xs text-slate-500">
                {item.actor} · <span className="font-medium text-slate-700">{item.target}</span>
              </p>
            </div>
            <div className="flex items-center gap-2 sm:flex-col sm:items-end sm:gap-1">
              <Badge variant={mapStatusVariant(item.status)}>{item.status}</Badge>
              <span className="text-[11px] text-slate-400">{item.timestamp}</span>
            </div>
          </li>
        ))}
      </ul>
    </Card>
  );
}
