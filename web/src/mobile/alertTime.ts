import { displayTime } from "./displayTime";
export const stamp = (value: unknown) => typeof value === "number" && value ? displayTime(value, true) : "尚无记录";
