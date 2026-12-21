// hooks/usePersonasModels.ts
//
// The personas and models lobes serves and the conversation settings, moved out of App.tsx unchanged (the 400-line cap).

import { useEffect, useRef, useState } from "react";
import { fetchModels, type ConversationSettings, type ModelsInfo } from "../api/models";
import { listPersonas, type Persona } from "../api/personas";

export function usePersonasModels(appliedSecret: string) {
  const [personas, setPersonas] = useState<Persona[]>([]);
  const [builtinId, setBuiltinId] = useState("");
  const [models, setModels] = useState<ModelsInfo | null>(null);
  const [settings, setSettings] = useState<ConversationSettings>({});
  const [personasKey, setPersonasKey] = useState(0);
  useEffect(() => {
    let live = true;
    void listPersonas(appliedSecret).then((out) => {
      if (!live || !out.ok) return;
      setPersonas(out.personas);
      setBuiltinId(out.builtinId);
    });
    return () => {
      live = false;
    };
  }, [appliedSecret, personasKey]);
  // A reload restores what the live conversation runs under, once per secret: the first
  // models answer seeds the dock unless the operator has already picked something.
  const seeded = useRef<string | null>(null);
  // What the reload restored; "New conversation" drops it unless the operator changed it.
  const restored = useRef<ConversationSettings | null>(null);
  useEffect(() => {
    let live = true;
    const load = () =>
      void fetchModels(appliedSecret).then((out) => {
        if (!live || !out.ok) return;
        setModels(out.info);
        if (seeded.current !== appliedSecret) {
          seeded.current = appliedSecret;
          // A restored model must still be served and ready, or every send would be
          // refused for a choice the operator never made on this page (review #2 of #122).
          const live = { ...out.info.live };
          if (live.model && !out.info.roles.some((r) => r.role === live.model && r.ready)) delete live.model;
          restored.current = live;
          setSettings((cur) => (Object.keys(cur).length ? cur : live));
        }
      });
    load();
    const t = setInterval(load, 60_000);
    return () => {
      live = false;
      clearInterval(t);
    };
  }, [appliedSecret]);
  return { personas, builtinId, models, settings, setSettings, setPersonasKey, restored };
}
