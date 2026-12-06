import { useQuery } from "@tanstack/react-query";
import { Link, useParams, useSearchParams } from "react-router-dom";
import { api } from "../api";

export default function Library() {
  const { name = "" } = useParams();
  const [params, setParams] = useSearchParams();
  const view = params.get("view") ?? "failed-approaches";
  const q = params.get("q") ?? "";
  const offset = Number(params.get("offset") ?? "0");
  const results = useQuery({
    queryKey: ["library", name, view, q, offset],
    queryFn: ({ signal }) => api.library(name, view, q, offset, signal),
  });

  const nextOffset = results.data?.next_offset;

  return (
    <>
      <Link className="link" to={`/p/${encodeURIComponent(name)}`}>Back to project</Link>
      <h1>{name} results library</h1>
      <p className="muted">A passing gate does not approve a failed approach for reuse.</p>
      <form className="row" key={JSON.stringify([name, view, q])} onSubmit={(event) => {
        event.preventDefault();
        const fields = new FormData(event.currentTarget);
        setParams({ view: String(fields.get("view")), q: String(fields.get("q")).trim() });
      }}>
        <label>View <select name="view" defaultValue={view}>
          <option value="failed-approaches">Failed approaches</option>
          <option value="approved-bases">Approved bases</option>
          <option value="verified">Integrated candidates without Git publication</option>
        </select></label>
        <label>Search <input name="q" maxLength={160} defaultValue={q} /></label>
        <button className="btn">Search</button>
      </form>
      {results.isPending && <p>Loading library…</p>}
      {results.isError && <p role="alert">Could not load the library.</p>}
      {results.data?.entries.length === 0 && <p>No matching runs.</p>}
      {results.data?.entries.map((entry) => (
        <article className="card" key={entry.run_id}>
          <h2><Link className="link" to={entry.links.run}>{entry.run_id}</Link> · {entry.status}</h2>
          <p>{entry.goal}</p>
          {entry.reason && <p>{entry.reason}</p>}
          <p>Revision <code>{entry.revision ?? "not recorded"}</code></p>
          <p>Parent revision <code>{entry.parent_revision ?? "not recorded"}</code>
            {entry.links.parent && <> · <Link className="link" to={entry.links.parent}>Parent run</Link></>}
          </p>
          <p>{entry.publication} · Review {entry.review ?? "not recorded"} · Validation {
            entry.validation.stage ?? "not recorded"
          } {entry.validation.passed == null ? "" : entry.validation.passed ? "passed" : "failed"}
            {entry.validation.score != null && ` (score ${entry.validation.score})`}
          </p>
          <div className="row">
            <Link className="link" to={entry.links.evidence}>Validation and review evidence</Link>
            {entry.links.work_items && <a className="link" href={entry.links.work_items}>Work items</a>}
            {entry.links.report && <a className="link" href={entry.links.report}>Report record</a>}
          </div>
        </article>
      ))}
      <div className="row">
        {offset > 0 && <button className="btn" onClick={() =>
          setParams({ view, q, offset: String(Math.max(0, offset - 20)) })}>Previous</button>}
        {nextOffset != null && <button className="btn" onClick={() =>
          setParams({ view, q, offset: String(nextOffset) })}>Next</button>}
      </div>
    </>
  );
}
