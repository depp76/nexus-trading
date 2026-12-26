// What the page says of the server's start and retries (/api/universe `retry`, 2026-12-17):
// a LaunchDaemon starts before the Mac's network, waits for DNS, then tries a load that
// missed a part again after 30 s, doubling to 5 minutes.
import type { RetryStatus } from "../api";
import { marketName } from "./markets";

/** hh:mm:ss of the server's local ISO time ("2026-12-17T07:00:30"). */
function clock(iso: string | null): string {
  return iso ? iso.slice(11, 19) : "-";
}

/** "" when the server is neither waiting for the network nor retrying. */
export function retryText(retry: RetryStatus | null | undefined): string {
  if (!retry) return "";
  if (retry.waiting_for_network) return `네트워크 연결 대기 중 (${clock(retry.waiting_since)}부터)`;
  if (!retry.failures || !retry.next_retry_at) return "";
  const net = retry.network_down ? " · 네트워크 없음" : "";
  const missing = retry.missing_indices ?? [];
  // Every part came and only some index rows did not: the stocks are there, so no "load failed".
  if (!retry.failed_parts.length && missing.length) {
    return `지수 일부 없음 ${missing.join(", ")} (${retry.failures}회 시도${net}) · 다음 시도 ${clock(retry.next_retry_at)}`;
  }
  const parts = retry.failed_parts.length ? ` ${retry.failed_parts.map(marketName).join(", ")}` : "";
  return `불러오기 실패${parts} (${retry.failures}회 연속${net}) · 다음 시도 ${clock(retry.next_retry_at)}`;
}
