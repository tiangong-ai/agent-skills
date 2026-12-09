import { fileURLToPath } from "node:url";

/** A display command for POSIX shells or PowerShell. nextArgv is the portable interface. */
export function handoffCommand(args: string[]): {
  nextArgv: string[];
  nextCommand: string;
} {
  const nextArgv = [
    process.execPath,
    fileURLToPath(new URL("../acquire.ts", import.meta.url)),
    ...args,
  ];
  const windows = process.platform === "win32";
  const quoted = nextArgv.map(
    (arg) => "'" + arg.replaceAll("'", windows ? "''" : "'\\''") + "'",
  );
  return { nextArgv, nextCommand: (windows ? "& " : "") + quoted.join(" ") };
}
