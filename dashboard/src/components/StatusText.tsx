import { STATUS_LABEL } from "../lib/format";

/** Coloured text, not a badge, so tables don't become a wall of pills. */
export function StatusText({ status }: { status: string }) {
  return <span className={`status ${status}`}>{STATUS_LABEL[status] ?? status}</span>;
}
