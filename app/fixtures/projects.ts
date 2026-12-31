import type { ProjectFolders } from "../contract";
import { daysAgo, minutesAgo } from "./build";

/** What a project can be made of, on an invented machine. */
export const projectFolders: ProjectFolders = {
  roots: [
    { id: "r-90000001", name: "work" },
    { id: "r-90000002", name: "attic" },
  ],
  folders: [
    { id: "f-90000001", name: "tide-tables", root: "r-90000001", project: "tide-tables", changed_at: minutesAgo(12) },
    { id: "f-90000002", name: "sail-loft", root: "r-90000001", project: null, changed_at: minutesAgo(190) },
    { id: "f-90000003", name: "harbour", root: "r-90000001", project: null, changed_at: daysAgo(1) },
    { id: "f-90000004", name: "Rope and knots", root: "r-90000001", project: null, changed_at: daysAgo(3) },
    { id: "f-90000005", name: "harbor", root: "r-90000001", project: "harbor", changed_at: daysAgo(4) },
    { id: "f-90000006", name: "weather-vane", root: "r-90000002", project: null, changed_at: daysAgo(40) },
    { id: "f-90000007", name: "old-lighthouse", root: "r-90000002", project: null, changed_at: daysAgo(210) },
  ],
  github: true,
};
