import { createContext, useContext } from "react";

type Entry = { open: (ids?: string[]) => void; canStart: (ids: string[]) => boolean; label: string; busy: boolean };
export const Series = createContext<Entry | null>(null);
export const useSeries = () => useContext(Series);

