import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

interface OpenAPISpec {
  openapi: string;
  paths: Record<string, Record<string, unknown>>;
  components?: {
    schemas?: Record<string, {
      additionalProperties?: boolean;
      properties?: Record<string, unknown>;
    }>;
  };
}

describe("OpenAPI backend-frontend contract", () => {
  const schemaPath = resolve(process.cwd(), "../backend/docs/openapi.json");
  const spec = JSON.parse(readFileSync(schemaPath, "utf-8")) as OpenAPISpec;

  it("exposes all required MS-DRG, analytics, audit, and benchmark endpoints", () => {
    expect(spec.openapi.startsWith("3.")).toBe(true);
    const paths = spec.paths;

    expect(paths["/health"]?.get).toBeDefined();
    expect(paths["/api/v1/meta"]?.get).toBeDefined();
    expect(paths["/api/v1/presets"]?.get).toBeDefined();
    expect(paths["/api/v1/group"]?.post).toBeDefined();
    expect(paths["/api/v1/cases/ingest"]?.post).toBeDefined();
    expect(paths["/api/v1/cases/analytics"]?.get).toBeDefined();
    expect(paths["/api/v1/audit/upcoding"]?.get).toBeDefined();
    expect(paths["/api/v1/audit/upcoding"]?.post).toBeDefined();
    expect(paths["/api/v1/benchmarks"]?.get).toBeDefined();
    expect(paths["/api/v1/benchmarks"]?.post).toBeDefined();
  });

  it("enforces extra=forbid (additionalProperties: false) on all strict request models", () => {
    const schemas = spec.components?.schemas ?? {};
    const requestModels = [
      "GroupRequest",
      "IngestCasesRequest",
      "InpatientCaseInput",
      "AuditEncounterRequest",
      "BenchmarkIngestRequest",
      "CmsBenchmarkInput",
    ];
    for (const modelName of requestModels) {
      expect(schemas[modelName], `${modelName} missing from OpenAPI`).toBeDefined();
      expect(schemas[modelName]?.additionalProperties).toBe(false);
    }
  });

  it("keeps GroupResponse fields aligned with frontend TypeScript types", () => {
    const props = spec.components?.schemas?.GroupResponse?.properties ?? {};
    for (const key of [
      "drg_code",
      "drg_title",
      "mdc_code",
      "mdc_title",
      "version",
      "is_surgical",
      "is_medical",
      "severity_tier",
      "cms_benchmark",
      "upstream_parity",
      "sensitivity",
      "principal_permutations",
    ]) {
      expect(props[key], `GroupResponse.${key} missing`).toBeDefined();
    }
  });
});
