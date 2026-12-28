import { RotateCw } from "lucide-react";
import { use } from "react";
import { NewVersionContext } from "../lib/version";
import { useOnItsWay } from "./not-sent";
import { Button } from "./ui/button";

/**
 * The bot has a newer app than this one. It waits for a tap: loading again by
 * itself would stop a recording, or a message on its way.
 */
export function NewVersion() {
  const newer = use(NewVersionContext);
  const sending = useOnItsWay().some(({ at }) => at === null);
  return (
    <div role="status" className="px-5 pt-3 empty:hidden">
      {newer && !sending && (
        <Button className="text-sm" onClick={() => window.location.reload()}>
          <RotateCw aria-hidden />
          New version
        </Button>
      )}
    </div>
  );
}
