import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api";
import { Pill } from "./Pill";

export function ProjectQueue({ project, enabled }: { project: string; enabled: boolean }) {
  const queryClient = useQueryClient();
  const queryKey = ["project-queue", project];
  const [goal, setGoal] = useState("");
  const [priority, setPriority] = useState("0");
  const queue = useQuery({
    queryKey,
    queryFn: ({ signal }) => api.projectQueue(project, signal),
    refetchInterval: 5000,
    refetchIntervalInBackground: true,
  });
  const refresh = () => queryClient.invalidateQueries({ queryKey });
  const add = useMutation({
    mutationFn: () => api.enqueueTask(project, goal.trim(), Number(priority)),
    onSuccess: () => { setGoal(""); return refresh(); },
  });
  const skip = useMutation({
    mutationFn: (id: number) => api.skipTask(project, id),
    onSuccess: refresh,
  });
  const error = queue.error || add.error || skip.error;
  return (
    <section className="card" aria-label="Task queue">
      <div className="card-title">Task queue</div>
      <form className="row" onSubmit={(event) => {
        event.preventDefault();
        if (enabled && goal.trim() && !add.isPending) add.mutate();
      }}>
        <input className="input" aria-label="Task goal" placeholder="Task goal" maxLength={4000}
          required value={goal} onChange={(event) => setGoal(event.target.value)} />
        <label>Priority <input className="input" type="number" step={1} min={-2147483648}
          max={2147483647} value={priority} onChange={(event) => setPriority(event.target.value)} /></label>
        <button className="btn" disabled={!enabled || !goal.trim() || add.isPending}>Add task</button>
      </form>
      {error && <p className="err small">{String(error)}</p>}
      {queue.isPending && <p className="muted">Loading queue…</p>}
      {queue.data?.length === 0 && <p className="muted">No tasks yet.</p>}
      {!!queue.data?.length && (
        <ul>
          {queue.data.map((task) => (
            <li key={task.id}>
              {task.goal} <span className="muted">· priority {task.priority}</span>{" "}
              <Pill status={task.status} />{" "}
              {task.run_id && <Link to={`/r/${task.run_id}`}>Run {task.run_id}</Link>}{" "}
              {task.status === "blocked" && (
                <button className="btn" disabled={skip.isPending} onClick={() => skip.mutate(task.id)}>
                  Skip blocked task
                </button>
              )}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
