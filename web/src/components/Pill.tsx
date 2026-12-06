export function Pill({ status }: { status: string }) {
  const s = (status || "idle").toLowerCase().replace(/[^a-z0-9_-]/g, "");
  return <span className={`pill ${s}`}>{status}</span>;
}
