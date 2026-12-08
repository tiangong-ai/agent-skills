import assert from "node:assert/strict";
import { existsSync, mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, resolve } from "node:path";
import { spawnSync } from "node:child_process";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { verifyDataSkillRequirement } from "../data-skill-binding.mjs";

const REPOSITORY_ROOT = resolve(
  dirname(fileURLToPath(import.meta.url)),
  "../..",
);
const CLI_PACKAGE = process.env.TIANGONG_DATA_CLI_PACKAGE;
const CLI_VERSION = process.env.TIANGONG_DATA_CLI_VERSION;
const RUN_INSTALL_SMOKE =
  process.env.TIANGONG_DATA_SKILLS_RUN_INSTALL_SMOKE === "1";
const PILOTS = [
  {
    skill: "airnow-hourly-obs-fetch",
    capability: "airnow.hourly-observations",
    operations: ["fetch-hourly"],
  },
  {
    skill: "bluesky-cascade-fetch",
    capability: "bluesky.public-posts",
    operations: ["fetch-cascades"],
  },
  {
    skill: "epa-eis-records-fetch",
    capability: "epa.eis-records",
    operations: ["search"],
  },
  {
    skill: "federal-register-doc-fetch",
    capability: "federal-register.documents",
    operations: ["search"],
  },
  {
    skill: "gdelt-doc-search",
    capability: "gdelt.doc-search",
    operations: ["search"],
    suspended: true,
  },
  {
    skill: "gdelt-events-fetch",
    capability: "gdelt.events",
    operations: ["fetch"],
  },
  {
    skill: "gdelt-gkg-fetch",
    capability: "gdelt.gkg",
    operations: ["fetch"],
  },
  {
    skill: "gdelt-mentions-fetch",
    capability: "gdelt.mentions",
    operations: ["fetch"],
  },
  {
    skill: "gdelt-web-ngrams-search",
    capability: "gdelt.web-ngrams",
    operations: ["search"],
  },
  {
    skill: "google-patents-fetch",
    capability: "google-patents.patents",
    operations: ["download-pdf", "fetch-details", "search"],
    optionalCredential: true,
  },
  {
    skill: "nasa-firms-fire-fetch",
    capability: "nasa-firms.active-fire",
    operations: ["fetch-area"],
    requiredCredential: true,
  },
  {
    skill: "open-meteo-air-quality-fetch",
    capability: "open-meteo.air-quality",
    operations: ["fetch-hourly"],
  },
  {
    skill: "open-meteo-flood-fetch",
    capability: "open-meteo.flood",
    operations: ["fetch-daily"],
  },
  {
    skill: "open-meteo-historical-fetch",
    capability: "open-meteo.historical-weather",
    operations: ["fetch"],
  },
  {
    skill: "openaq-data-fetch",
    capability: "openaq.air-quality",
    operations: ["fetch-sensor-measurements", "search-locations"],
    requiredCredential: true,
  },
  {
    skill: "regulationsgov-attachments-fetch",
    capability: "regulations-gov.attachments",
    operations: ["download"],
    requiredCredential: true,
    suspended: true,
  },
  {
    skill: "regulationsgov-comment-detail-fetch",
    capability: "regulations-gov.comments",
    operations: ["fetch-details"],
    requiredCredential: true,
    suspended: true,
  },
  {
    skill: "regulationsgov-comments-fetch",
    capability: "regulations-gov.comments",
    operations: ["search"],
    requiredCredential: true,
    suspended: true,
  },
  {
    skill: "usbr-project-records-fetch",
    capability: "usbr.project-records",
    operations: ["fetch"],
    suspended: true,
  },
  {
    skill: "usbr-rise-fetch",
    capability: "usbr.rise",
    operations: ["discover-items", "fetch-results"],
    suspended: true,
  },
  {
    skill: "usgs-water-iv-fetch",
    capability: "usgs.water-instantaneous-values",
    operations: ["fetch"],
  },
  {
    skill: "youtube-comments-fetch",
    capability: "youtube.public-content",
    operations: ["fetch-comments"],
    requiredCredential: true,
  },
  {
    skill: "youtube-video-search",
    capability: "youtube.public-content",
    operations: ["search-videos"],
    requiredCredential: true,
  },
];

function run(command, args, options = {}) {
  const result = spawnSync(command, args, {
    cwd: options.cwd,
    encoding: "utf8",
    env: options.env,
    input: options.input,
    maxBuffer: 32 * 1024 * 1024,
    timeout: 240_000,
  });
  if (result.error) {
    throw result.error;
  }
  return result;
}

function readInstalledRequirement(consumer, pilot) {
  return JSON.parse(
    readFileSync(
      resolve(
        consumer,
        ".agents/skills",
        pilot.skill,
        "references/tiangong-data-requirement.json",
      ),
      "utf8",
    ),
  );
}

function resolveExampleRequests(skill, manifest) {
  return [...skill.matchAll(/```json\n([\s\S]*?)\n```/g)].map((match) => {
    const example = JSON.parse(match[1]);
    const operation = manifest.operations.find(
      (candidate) => candidate.operationId === example.operationId,
    );
    assert.ok(operation, `Missing example operation: ${example.operationId}`);
    if (example.capabilityVersion === "<describe.manifest.capabilityVersion>") {
      example.capabilityVersion = manifest.capabilityVersion;
    }
    if (
      /^<describe\.manifest\.operations\[\d+\]\.operationVersion>$/.test(
        example.operationVersion,
      )
    ) {
      example.operationVersion = operation.operationVersion;
    }
    return example;
  });
}

const VALIDATE_EXAMPLES = `
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";

let sdkUrl;
try {
  sdkUrl = import.meta.resolve("@tiangong-ai/cli/data");
} catch (error) {
  throw new Error("The selected smoke CLI must export @tiangong-ai/cli/data for example validation.", { cause: error });
}
const { builtInDataRegistry } = await import(sdkUrl);
const { Ajv2020 } = createRequire(sdkUrl)("ajv/dist/2020.js");
const schema = JSON.parse(readFileSync(new URL("./schemas/run-request.v1.json", sdkUrl), "utf8"));
const ajv = new Ajv2020({ allErrors: true, allowUnionTypes: true, strict: true, validateFormats: false });
const validateRequest = ajv.compile(schema);
for (const example of JSON.parse(readFileSync(0, "utf8"))) {
  assert.equal(validateRequest(example), true, JSON.stringify(validateRequest.errors));
  const connector = builtInDataRegistry.registered(example.capabilityId);
  assert.ok(connector, example.capabilityId);
  const operation = connector.operations.get(example.operationId);
  assert.ok(operation, example.operationId);
  assert.equal(example.capabilityVersion, connector.manifest.capabilityVersion);
  assert.equal(example.operationVersion, operation.manifest.operationVersion);
  assert.equal(operation.validateInput(example.input), true, JSON.stringify(operation.validateInput.errors));
}
`;

test("Google Patents examples resolve exact versions by operation ID", () => {
  const skill = readFileSync(
    resolve(REPOSITORY_ROOT, "google-patents-fetch/SKILL.md"),
    "utf8",
  );
  const manifest = {
    capabilityVersion: "1.2.3",
    operations: [
      { operationId: "search", operationVersion: "1.4.0" },
      { operationId: "download-pdf", operationVersion: "1.5.0" },
      { operationId: "fetch-details", operationVersion: "1.6.0" },
    ],
  };
  const examples = resolveExampleRequests(skill, manifest);
  assert.deepEqual(
    examples.map(({ operationId, capabilityVersion, operationVersion }) => ({
      operationId,
      capabilityVersion,
      operationVersion,
    })),
    [
      {
        operationId: "download-pdf",
        capabilityVersion: "1.2.3",
        operationVersion: "1.5.0",
      },
      {
        operationId: "fetch-details",
        capabilityVersion: "1.2.3",
        operationVersion: "1.6.0",
      },
      {
        operationId: "search",
        capabilityVersion: "1.2.3",
        operationVersion: "1.4.0",
      },
    ],
  );
  assert.throws(
    () => resolveExampleRequests(skill, { ...manifest, operations: [] }),
    /Missing example operation: download-pdf/,
  );
});

test(
  "copy and symlink installs verify requirements against the exact smoke CLI",
  { skip: !RUN_INSTALL_SMOKE },
  () => {
    assert.match(CLI_VERSION ?? "", /^\d+\.\d+\.\d+$/);
    assert.ok(CLI_PACKAGE, "TIANGONG_DATA_CLI_PACKAGE is required");

    const temporaryRoot = mkdtempSync(
      resolve(tmpdir(), "tiangong-data-skills-install-"),
    );
    try {
      const npmCache = resolve(temporaryRoot, "npm-cache");
      for (const installMode of ["copy", "symlink"]) {
        const consumer = resolve(temporaryRoot, installMode);
        const home = resolve(consumer, "home");
        const environment = {
          ...process.env,
          CI: "1",
          HOME: home,
          NO_COLOR: "1",
          npm_config_cache: npmCache,
        };
        for (const name of Object.keys(environment)) {
          if (
            /AIRNOW|BLUESKY|FEDERAL_REGISTER|GDELT|NASA|FIRMS|OPENAQ|OPEN_METEO|REGGOV|SEARCHAPI|SERPAPI|USGS|YOUTUBE|TIANGONG.*KEY/i.test(
              name,
            )
          ) {
            delete environment[name];
          }
        }
        assert.equal(run("mkdir", ["-p", home]).status, 0);
        assert.equal(run("git", ["init", "-q"], { cwd: consumer }).status, 0);
        const cliInstall = run(
          "npm",
          ["install", "--no-audit", "--no-fund", "--save-exact", CLI_PACKAGE],
          { cwd: consumer, env: environment },
        );
        assert.equal(
          cliInstall.status,
          0,
          cliInstall.stderr || cliInstall.stdout,
        );
        const cliManifest = JSON.parse(
          readFileSync(
            resolve(consumer, "node_modules/@tiangong-ai/cli/package.json"),
            "utf8",
          ),
        );
        assert.ok(
          cliManifest.exports?.["./data"],
          "The selected smoke CLI must export @tiangong-ai/cli/data for example validation.",
        );

        for (const pilot of PILOTS) {
          const installArguments = [
            "--yes",
            "skills@1.5.22",
            "add",
            REPOSITORY_ROOT,
            "--skill",
            pilot.skill,
            "--agent",
            "codex",
            "--yes",
          ];
          if (installMode === "copy") {
            installArguments.push("--copy");
          }
          const install = run("npx", installArguments, {
            cwd: consumer,
            env: environment,
          });
          assert.equal(install.status, 0, install.stderr || install.stdout);

          const installed = resolve(consumer, ".agents/skills", pilot.skill);
          for (const relative of [
            "SKILL.md",
            "agents/openai.yaml",
            "references/tiangong-data-requirement.json",
          ]) {
            assert.equal(
              existsSync(resolve(installed, relative)),
              true,
              relative,
            );
          }
          assert.equal(existsSync(resolve(installed, "scripts")), false);
          assert.equal(existsSync(resolve(installed, "assets")), false);
          const requirement = readInstalledRequirement(consumer, pilot);
          assert.equal(requirement.capabilityId, pilot.capability);
          assert.deepEqual(
            Object.keys(requirement.operations),
            pilot.operations,
          );
          assert.equal("generatedWithCliVersion" in requirement, false);
        }

        const cli = [
          resolve(consumer, "node_modules/@tiangong-ai/cli/bin/tiangong-ai.js"),
        ];
        const version = run(process.execPath, [...cli, "--version"], {
          cwd: consumer,
          env: environment,
        });
        assert.equal(version.status, 0, version.stderr);
        assert.equal(version.stdout.trim(), CLI_VERSION);

        const catalog = run(
          process.execPath,
          [...cli, "data", "catalog", "--json"],
          {
            cwd: consumer,
            env: environment,
          },
        );
        assert.equal(catalog.status, 0, catalog.stderr);
        assert.equal(
          JSON.parse(catalog.stdout).capabilities.length >= 19,
          true,
        );

        for (const pilot of PILOTS) {
          const describe = run(
            process.execPath,
            [...cli, "data", "describe", pilot.capability, "--json"],
            { cwd: consumer, env: environment },
          );
          assert.equal(describe.status, 0, describe.stderr);
          const describeEnvelope = JSON.parse(describe.stdout);
          const manifest = describeEnvelope.manifest;
          assert.equal(manifest.capabilityId, pilot.capability);
          verifyDataSkillRequirement({
            requirement: readInstalledRequirement(consumer, pilot),
            describe: describeEnvelope,
          });
          if (pilot.skill === "google-patents-fetch") {
            const skill = readFileSync(
              resolve(consumer, ".agents/skills", pilot.skill, "SKILL.md"),
              "utf8",
            );
            const examples = resolveExampleRequests(skill, manifest);
            assert.deepEqual(
              examples.map((example) => example.operationId).sort(),
              [...pilot.operations].sort(),
            );
            const validation = run(
              process.execPath,
              ["--input-type=module", "--eval", VALIDATE_EXAMPLES],
              {
                cwd: consumer,
                env: environment,
                input: JSON.stringify(examples),
              },
            );
            assert.equal(
              validation.status,
              0,
              validation.stderr || validation.stdout,
            );
          }

          const doctor = run(
            process.execPath,
            [...cli, "data", "doctor", pilot.capability, "--json"],
            { cwd: consumer, env: environment },
          );
          const doctorBlocked = Boolean(
            pilot.suspended || pilot.requiredCredential,
          );
          assert.equal(doctor.status, doctorBlocked ? 3 : 0, doctor.stderr);
          const doctorEnvelope = JSON.parse(doctor.stdout);
          assert.equal(
            doctorEnvelope.status,
            doctorBlocked
              ? "blocked"
              : pilot.optionalCredential
                ? "degraded"
                : "ready",
          );
          if (pilot.suspended) {
            assert.equal(manifest.availability?.status, "suspended");
            const availabilityCheck = doctorEnvelope.checks.find(
              (check) => check.checkId === "availability",
            );
            assert.equal(availabilityCheck?.status, "fail");
            assert.equal(
              availabilityCheck?.details?.reasonCode,
              manifest.availability.reasonCode,
            );
          }

          for (const operationId of pilot.operations) {
            const operation = manifest.operations.find(
              (candidate) => candidate.operationId === operationId,
            );
            assert.ok(operation, operationId);
            const blocked = run(
              process.execPath,
              [
                ...cli,
                "data",
                "run",
                pilot.capability,
                operationId,
                "--input",
                "-",
                "--json",
              ],
              {
                cwd: consumer,
                env: environment,
                input: `${JSON.stringify({
                  schemaVersion: "tiangong.data.run-request.v1",
                  capabilityId: pilot.capability,
                  capabilityVersion: manifest.capabilityVersion,
                  operationId,
                  operationVersion: operation.operationVersion,
                  input: { __offlineSmoke: true },
                })}\n`,
              },
            );
            assert.notEqual(blocked.status, 0);
            const blockedResult = JSON.parse(blocked.stdout);
            assert.equal(blockedResult.status, "blocked");
            assert.equal(
              blockedResult.errors[0]?.code,
              pilot.suspended ? "capability-unavailable" : "invalid-request",
            );
          }
        }
      }
    } finally {
      rmSync(temporaryRoot, { recursive: true, force: true });
    }
  },
);
