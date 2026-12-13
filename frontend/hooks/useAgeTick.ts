import { useEffect, useState } from "react";

/**
 * Re-render every 30 s so relative ages ("3m ago") stay honest while nothing
 * else changes. Without it a row printed its age once and froze, so one
 * screen showed the same run at three different ages.
 */
export function useAgeTick(intervalMs = 30_000): void {
  const [, setTick] = useState(0);
  useEffect(() => {
    const id = setInterval(() => setTick((t) => t + 1), intervalMs);
    return () => clearInterval(id);
  }, [intervalMs]);
}
