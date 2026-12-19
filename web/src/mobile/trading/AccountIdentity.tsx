import { ChevronDown, CircleCheck, CirclePause } from "lucide-react";
import { Badge } from "../components/ui/badge";
import type { ConnectionDisplay } from "./accountConnection";
import { accountMode, type Account } from "./trading";

export const executionEnabled = (account: Account) =>
  account.enabled ?? !account.blockers.includes("ACCOUNT_DISABLED");

export function AccountIdentity({ account, connection, permission, picker = false, compact = false }: {
  account: Account;
  connection?: ConnectionDisplay;
  permission?: boolean;
  picker?: boolean;
  compact?: boolean;
}) {
  const total = account.archive_account_ids?.length;
  const archived = account.identity.environment === "archived";
  const PermissionIcon = permission ? CircleCheck : CirclePause;
  const permissionLabel = permission ? "交易许可已开启" : "交易许可已关闭";
  return <span className="trading-account-name" data-compact={compact || undefined}>
    <span className="trading-account-heading">
      {!archived && connection && <span className="trading-connection-lamp" data-state={connection.state}
        role="img" aria-label={connection.label} />}
      <span className="trading-account-broker">{account.identity.broker || (archived ? "历史账户" : "交易账户")}</span>
      {picker && <ChevronDown className="trading-account-chevron" aria-hidden="true" />}
    </span>
    <span className="trading-account-details">
      <span className="trading-account-login">
        {total != null ? `${total} 个账户` : account.display_login ?? account.identity.login}
      </span>
      <span className="trading-account-tags">
        {total == null && <Badge variant="outline" data-kind="mode" data-mode={archived ? "live" : account.identity.environment}>
          MT4 {archived ? "实盘" : accountMode(account)}
        </Badge>}
        {!compact && account.identity.currency && <Badge variant="outline" data-kind="currency">{account.identity.currency}</Badge>}
        {archived && account.archive_first_year != null && <Badge variant="outline" data-kind="year">{account.archive_first_year}</Badge>}
        {archived && total == null && <Badge variant="outline" data-kind="archive">已归档</Badge>}
        {!archived && permission !== undefined && <span className="trading-channel" data-enabled={permission}
          role="img" aria-label={permissionLabel} title={permissionLabel}><PermissionIcon aria-hidden="true" /></span>}
      </span>
    </span>
  </span>;
}
