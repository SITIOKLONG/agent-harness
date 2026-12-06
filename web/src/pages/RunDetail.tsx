import { useParams } from "react-router-dom";
import { RunView } from "../components/RunView";

export default function RunDetail() {
  const { id = "" } = useParams();
  return (
    <>
      <section className="hero small">
        <div>
          <div className="eyebrow">run</div>
          <h1 className="mono">{id}</h1>
        </div>
      </section>
      {id ? <RunView runId={id} /> : <div className="empty">missing run id</div>}
    </>
  );
}
