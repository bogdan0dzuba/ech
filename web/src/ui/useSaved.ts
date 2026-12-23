import { useEffect, useRef, useState, type Dispatch, type SetStateAction } from "react";

/** Поле с сохраненным значением: нетронутое следует за сохраненным, выбранное человеком остается. */
export function useSaved<T>(saved: T): [T, Dispatch<SetStateAction<T>>] {
  const [value, setValue] = useState(saved);
  const seen = useRef(saved);
  useEffect(() => {
    const before = seen.current;
    seen.current = saved;
    if (before !== saved) setValue((now) => (now === before ? saved : now));
  }, [saved]);
  return [value, setValue];
}
