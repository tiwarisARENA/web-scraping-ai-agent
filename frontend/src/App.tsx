import { useEffect } from "react";
import { HeaderBar } from "./components/layout/HeaderBar";
import { ConfigDrawer } from "./components/layout/ConfigDrawer";
import { TaskStudioPane } from "./components/left-pane/TaskStudioPane";
import { PipelineExecutionPane } from "./components/center-pane/PipelineExecutionPane";
import { OutputInspectorPane } from "./components/right-pane/OutputInspectorPane";
import { useAgentStore } from "./store/useAgentStore";

export default function App() {
  const bootstrap = useAgentStore((state) => state.bootstrap);

  useEffect(() => {
    void bootstrap();
    return () => {
      const state = useAgentStore.getState();
      state.stopStream();
      state.stopTimer();
    };
  }, [bootstrap]);

  return (
    <div className="flex h-screen min-h-0 flex-col overflow-hidden bg-slate-950 text-slate-200">
      <HeaderBar />
      <div className="flex min-h-0 flex-1 flex-col overflow-y-auto lg:grid lg:grid-cols-[25%_45%_30%] lg:overflow-hidden">
        <div className="h-[78vh] shrink-0 lg:h-full lg:min-h-0">
          <TaskStudioPane />
        </div>
        <div className="h-[96vh] shrink-0 lg:h-full lg:min-h-0">
          <PipelineExecutionPane />
        </div>
        <div className="h-[88vh] shrink-0 lg:h-full lg:min-h-0">
          <OutputInspectorPane />
        </div>
      </div>
      <ConfigDrawer />
    </div>
  );
}
