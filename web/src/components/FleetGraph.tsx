import { Background, Controls, ReactFlow, type Edge, type Node, type NodeProps } from "@xyflow/react";

type DeskData = { title: string; sub: string; kind?: string };

function DeskNode(props: NodeProps) {
  const d = props.data as unknown as DeskData;
  const kind = d.kind ?? "desk";
  return (
    <div className={kind === "verifier" ? "verifier" : `desk ${kind}`}>
      <div className="t">{d.title}</div>
      <div className="s">{d.sub}</div>
    </div>
  );
}

const nodeTypes = { desk: DeskNode };

export function FleetGraph({ running, merged, blocked }: { running: number; merged: number; blocked: number }) {
  const nodes: Node<DeskData>[] = [
    { id: "verifier", type: "desk", position: { x: 280, y: 190 }, data: { title: "VERIFIER", sub: `${merged} accepted`, kind: "verifier" } },
    { id: "strategy", type: "desk", position: { x: 10, y: 30 }, data: { title: "Strategy", sub: "1 orchestrator" } },
    { id: "builders", type: "desk", position: { x: 10, y: 330 }, data: { title: "Builders", sub: `${running} running` } },
    { id: "red", type: "desk", position: { x: 500, y: 30 }, data: { title: "Red team", sub: `${blocked} blocked` } },
    { id: "publisher", type: "desk", position: { x: 500, y: 330 }, data: { title: "Publisher", sub: "checker · hub" } },
    { id: "prune", type: "desk", position: { x: 280, y: 420 }, data: { title: "Prune", sub: "dead ends" } },
  ];

  const edge = (id: string, source: string, target: string, color: string): Edge => ({
    id,
    source,
    target,
    animated: true,
    style: { stroke: color, strokeWidth: 1.5 },
  });

  const edges: Edge[] = [
    edge("e1", "strategy", "verifier", "#39424f"),
    edge("e2", "builders", "verifier", "#39424f"),
    edge("e3", "verifier", "red", "#7ee787"),
    edge("e4", "verifier", "publisher", "#7ee787"),
    edge("e5", "verifier", "prune", "#f2cc60"),
  ];

  return (
    <div className="fleet">
      <ReactFlow
        nodes={nodes}
        edges={edges}
        nodeTypes={nodeTypes}
        fitView
        fitViewOptions={{ padding: 0.25 }}
        nodesDraggable={false}
        nodesConnectable={false}
        elementsSelectable={false}
        proOptions={{ hideAttribution: true }}
      >
        <Background color="#1b222c" gap={22} />
        <Controls showInteractive={false} />
      </ReactFlow>
    </div>
  );
}
