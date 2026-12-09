import path from 'path';
import fs from 'fs';
import { describe, beforeAll, afterAll, test, expect } from 'vitest';
import { buildFunction, getFunctionInfo, loadSchema, loadInputQuery, loadFixture, validateTestAssets, runFunction } from '@shopify/shopify-function-test-helpers';

describe('Validación de placa', () => {
  let schema;
  let functionInfo;
  let schemaPath;
  let targeting;
  let functionRunnerPath;
  let wasmPath;
  const functionDir = path.dirname(__dirname);
  const appConfigPath = path.join(functionDir, '../../shopify.app.toml');
  let removeFixtureConfig = false;

  beforeAll(async () => {
    if (!fs.existsSync(appConfigPath)) {
      fs.writeFileSync(appConfigPath, [
        'name = "Fixture local de pruebas"',
        'client_id = "local-fixture-not-a-credential"',
        'application_url = "http://localhost:3000"',
        'embedded = true',
        '',
        '[auth]',
        'redirect_urls = ["http://localhost:3000/auth/callback"]',
        '',
        '[webhooks]',
        'api_version = "2026-07"',
        '',
      ].join('\n'));
      removeFixtureConfig = true;
    }
    await buildFunction(functionDir);
    functionInfo = await getFunctionInfo(functionDir);
    ({ schemaPath, functionRunnerPath, wasmPath, targeting } = functionInfo);
    schema = await loadSchema(schemaPath);
  }, 45000);

  afterAll(() => {
    if (removeFixtureConfig) fs.rmSync(appConfigPath, { force: true });
  });

  const fixturesDir = path.join(__dirname, 'fixtures');
  const fixtureFiles = fs
    .readdirSync(fixturesDir)
    .filter((file) => file.endsWith('.json'))
    .map((file) => path.join(fixturesDir, file));

  fixtureFiles.forEach((fixtureFile) => {
    test(`runs ${path.relative(fixturesDir, fixtureFile)}`, async () => {
      const fixture = await loadFixture(fixtureFile);
      const targetInputQueryPath = targeting[fixture.target].inputQueryPath;
      const inputQueryAST = await loadInputQuery(targetInputQueryPath);

      const validationResult = await validateTestAssets({ schema, fixture, inputQueryAST });
      expect(validationResult.inputQuery.errors).toEqual([]);
      expect(validationResult.inputFixture.errors).toEqual([]);
      expect(validationResult.outputFixture.errors).toEqual([]);

      const runResult = await runFunction(fixture, functionRunnerPath, wasmPath, targetInputQueryPath, schemaPath);
      expect(runResult.error).toBeNull();
      expect(runResult.result.output).toEqual(fixture.expectedOutput);
    }, 10000);
  });
});
