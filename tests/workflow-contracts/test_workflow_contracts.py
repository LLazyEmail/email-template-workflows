#!/usr/bin/env python3
"""Workflow and composite action contract tests.

Needs PyYAML (the same dependency as tests/check-action.py):

    python3 -m unittest discover -s tests/workflow-contracts -p 'test_*.py' -v

.github/workflows/workflow-contracts.yml runs these tests on every pull request.
This repository publishes a composite action; workflow_call checks also apply to
any reusable workflows added later, and their validators are tested with fixtures.
"""
import copy
import re
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
SELF = "LLazyEmail/email-template-workflows"
SHA = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:/[^@\s]+)?@[0-9a-f]{40}")
DOCKER = re.compile(r"docker://[^@\s]+@sha256:[0-9a-f]{64}")
EXPRESSION = re.compile(r"\${\{(.*?)\}\}", re.S)
NAME = r"([A-Za-z_][A-Za-z0-9_-]*)"

PERMISSION_SCOPES = {
    "actions", "artifact-metadata", "attestations", "checks", "code-quality",
    "contents", "deployments", "discussions", "id-token", "issues", "models",
    "packages", "pages", "pull-requests", "repository-projects",
    "security-events", "statuses",
}

# Write access is limited to workflows that publish releases, post comments,
# or maintain pull requests. Everything else must be read-only.
WRITE_PERMISSIONS = {
    ".github/workflows/release-changelog-pr.yml": {
        "workflow": {"contents", "pull-requests"},
    },
    ".github/workflows/release.yml": {"workflow": {"contents"}},
    ".github/workflows/tag-release.yml": {"workflow": {"contents"}},
    ".github/workflows/auto-rebase-prs.yml": {
        "workflow": {"contents", "pull-requests"},
    },
    ".github/workflows/fixture-render.yml": {
        "render": {"pull-requests"},
    },
}

TYPES = {
    "string": lambda v: isinstance(v, str),
    "boolean": lambda v: isinstance(v, bool),
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
}


class StrictLoader(yaml.SafeLoader):
    """Safe YAML loader that rejects duplicate mapping keys."""


def unique_mapping(loader, node, deep=False):
    if not isinstance(node, yaml.MappingNode):
        raise yaml.YAMLError("expected a YAML mapping")
    seen = set()
    for key_node, _ in node.value:
        key = loader.construct_object(key_node, deep=deep)
        try:
            duplicate = key in seen
        except TypeError as exc:
            raise yaml.YAMLError(f"line {key_node.start_mark.line + 1}: invalid mapping key") from exc
        if duplicate:
            raise yaml.YAMLError(f"line {key_node.start_mark.line + 1}: duplicate key {key!r}")
        seen.add(key)
    return yaml.SafeLoader.construct_mapping(loader, node, deep=deep)


StrictLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, unique_mapping)


def parse(text):
    data = yaml.load(text, Loader=StrictLoader)
    if not isinstance(data, dict):
        raise yaml.YAMLError("document must be a single mapping")
    # PyYAML reads the unquoted GitHub key "on" as boolean True.
    if True in data:
        if "on" in data:
            raise yaml.YAMLError("document declares both 'on' and 'true'")
        data["on"] = data.pop(True)
    return data


def read(path):
    return (ROOT / path).read_text(encoding="utf-8")


def discover(directory):
    return sorted(
        p.relative_to(ROOT).as_posix()
        for p in (ROOT / directory).iterdir()
        if p.is_file() and p.suffix in {".yml", ".yaml"}
    )


def nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def triggers(workflow):
    on = workflow.get("on")
    if isinstance(on, str):
        return {on: None}
    if isinstance(on, list):
        return {event: None for event in on}
    return on if isinstance(on, dict) else {}


def section(mapping, key):
    value = mapping.get(key) if isinstance(mapping, dict) else None
    return value if isinstance(value, dict) else {}


def walk(value):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from walk(child)
    elif isinstance(value, list):
        for child in value:
            yield from walk(child)


def strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for child in value.values():
            yield from strings(child)
    elif isinstance(value, list):
        for child in value:
            yield from strings(child)


def expressions(value):
    """Yield GitHub expressions, including bare 'if' conditions."""
    if isinstance(value, dict):
        for key, child in value.items():
            if key == "if" and isinstance(child, str) and not EXPRESSION.search(child):
                yield child
            else:
                yield from expressions(child)
    elif isinstance(value, list):
        for child in value:
            yield from expressions(child)
    elif isinstance(value, str):
        yield from EXPRESSION.findall(value)


def refs(value, context):
    pattern = re.compile(
        r"(?<![\w.-])" + re.escape(context)
        + r"(?:\." + NAME + r"|\[\s*['\"]([^'\"]+)['\"]\s*\])"
    )
    return {
        match.group(1) or match.group(2)
        for expression in expressions(value)
        for match in pattern.finditer(expression)
    }


def step_refs(value):
    pattern = re.compile(r"(?<![\w.-])steps\." + NAME + r"(?:\.outputs\." + NAME + r")?")
    return {
        (match.group(1), match.group(2))
        for expression in expressions(value)
        for match in pattern.finditer(expression)
    }


def needs(job):
    value = job.get("needs", [])
    return [value] if isinstance(value, str) else list(value)


def permission_errors(permissions):
    if not isinstance(permissions, dict):
        return [f"permissions must be an explicit mapping, got {permissions!r}"]
    errors = []
    for scope, level in permissions.items():
        if scope not in PERMISSION_SCOPES:
            errors.append(f"unknown permission {scope!r}")
        if level not in ("read", "write", "none"):
            errors.append(f"invalid permission level for {scope}: {level!r}")
    return errors


def local_action(reference):
    folder = ROOT / reference
    for name in ("action.yml", "action.yaml"):
        candidate = folder / name
        if candidate.is_file():
            return candidate
    return None


def reference_errors(reference):
    if not isinstance(reference, str):
        return [f"action reference must be a string, got {reference!r}"]
    if reference in (".", "./") or reference.startswith("./"):
        target = (ROOT / reference).resolve()
        if not target.is_relative_to(ROOT.resolve()):
            return [f"local reference escapes the repository: {reference}"]
        if re.fullmatch(r"\./\.github/workflows/[^/]+\.ya?ml", reference):
            return [] if target.is_file() else [f"missing local workflow: {reference}"]
        return [] if local_action(reference) is not None else [f"missing local action: {reference}"]
    if SHA.fullmatch(reference) or DOCKER.fullmatch(reference):
        return []
    return [f"not pinned to a full commit SHA or image digest: {reference}"]


def local_workflow(reference):
    """Return the repository path of a locally resolvable reusable workflow."""
    if not isinstance(reference, str):
        return None
    if reference.startswith("./.github/workflows/"):
        return reference[2:]
    prefix = SELF.lower() + "/"
    if reference.lower().startswith(prefix):
        path = reference[len(prefix):].split("@", 1)[0]
        if path.startswith(".github/workflows/"):
            return path
    return None


def reusable_errors(workflow):
    events = triggers(workflow)
    if "workflow_call" not in events:
        return []
    call = events["workflow_call"]
    if call is None:
        call = {}
    if not isinstance(call, dict):
        return ["workflow_call must be a mapping or empty"]
    errors = []
    for key in sorted(set(call) - {"inputs", "outputs", "secrets"}, key=str):
        errors.append(f"workflow_call has unknown key {key!r}")
    for key in ("inputs", "outputs", "secrets"):
        if key in call and call[key] is not None and not isinstance(call[key], dict):
            errors.append(f"workflow_call.{key} must be a mapping")
    jobs = section(workflow, "jobs")

    for name, spec in section(call, "inputs").items():
        where = f"workflow_call.inputs.{name}"
        if not nonempty(name) or not isinstance(spec, dict):
            errors.append(f"{where} must be a named mapping")
            continue
        for key in sorted(set(spec) - {"description", "required", "default", "type"}, key=str):
            errors.append(f"{where} has unknown key {key!r}")
        kind = spec.get("type")
        if not isinstance(kind, str) or kind not in TYPES:
            errors.append(f"{where} has invalid type {kind!r}")
        elif "default" in spec and not TYPES[kind](spec["default"]):
            errors.append(f"{where} default does not match type {kind}")
        if "required" in spec and not isinstance(spec["required"], bool):
            errors.append(f"{where}.required must be a boolean")
        if "description" in spec and not nonempty(spec["description"]):
            errors.append(f"{where}.description must be a nonempty string")

    declared_inputs = set(section(call, "inputs")) | set(
        section(events.get("workflow_dispatch"), "inputs")
    )
    body = {key: value for key, value in workflow.items() if key != "on"}
    for name in sorted(refs(body, "inputs") - declared_inputs):
        errors.append(f"undefined reusable workflow input {name!r}")

    for name, spec in section(call, "secrets").items():
        where = f"workflow_call.secrets.{name}"
        if not isinstance(spec, dict):
            errors.append(f"{where} must be a mapping")
            continue
        for key in sorted(set(spec) - {"description", "required"}, key=str):
            errors.append(f"{where} has unknown key {key!r}")
        if "required" in spec and not isinstance(spec["required"], bool):
            errors.append(f"{where}.required must be a boolean")

    declared_secrets = {str(name).upper() for name in section(call, "secrets")}
    if set(events) == {"workflow_call"}:
        for name in sorted(refs(body, "secrets")):
            if name.upper() not in declared_secrets | {"GITHUB_TOKEN"}:
                errors.append(f"undefined reusable workflow secret {name!r}")

    for name, spec in section(call, "outputs").items():
        where = f"workflow_call.outputs.{name}"
        if not isinstance(spec, dict):
            errors.append(f"{where} must be a mapping")
            continue
        for key in sorted(set(spec) - {"description", "value"}, key=str):
            errors.append(f"{where} has unknown key {key!r}")
        value = spec.get("value")
        if value is None or value == "":
            errors.append(f"{where} must declare a value")
            continue
        if "description" in spec and not nonempty(spec["description"]):
            errors.append(f"{where}.description must be a nonempty string")
        for expression in expressions(value):
            for job, output in re.findall(r"(?<![\w.-])jobs\." + NAME + r"\.outputs\." + NAME, expression):
                if job not in jobs:
                    errors.append(f"{where} references undefined job {job!r}")
                elif output not in section(jobs[job], "outputs"):
                    errors.append(f"{where} references undefined output {job}.{output}")
    return errors


def caller_errors(job, callee):
    if "workflow_call" not in triggers(callee):
        return ["called workflow does not declare workflow_call"]
    call = triggers(callee)["workflow_call"] or {}
    errors = []
    declared = section(call, "inputs")
    passed = section(job, "with")
    for name, value in passed.items():
        if name not in declared:
            errors.append(f"passes undeclared input {name!r}")
            continue
        spec = declared[name]
        kind = spec.get("type") if isinstance(spec, dict) else None
        dynamic = isinstance(value, str) and bool(EXPRESSION.search(value))
        if not dynamic and isinstance(kind, str) and kind in TYPES and not TYPES[kind](value):
            errors.append(f"input {name!r} does not match type {kind}")
    for name, spec in declared.items():
        if isinstance(spec, dict) and spec.get("required") is True and name not in passed:
            errors.append(f"missing required input {name!r}")
    passed_secrets = job.get("secrets", {})
    if passed_secrets != "inherit":
        if not isinstance(passed_secrets, dict):
            errors.append("secrets must be a mapping or 'inherit'")
        else:
            declared_secrets = section(call, "secrets")
            for name in sorted(set(passed_secrets) - set(declared_secrets)):
                errors.append(f"passes undeclared secret {name!r}")
            for name, spec in declared_secrets.items():
                if isinstance(spec, dict) and spec.get("required") is True and name not in passed_secrets:
                    errors.append(f"missing required secret {name!r}")
    return errors


def action_for(reference):
    if not isinstance(reference, str):
        return None
    if reference in (".", "./") or reference.startswith("./"):
        path = local_action(reference)
        return parse(path.read_text(encoding="utf-8")) if path else None
    if reference.split("@", 1)[0].lower() == SELF.lower():
        return parse(read("action.yml"))
    return None


class WorkflowContracts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.paths = discover(".github/workflows")
        cls.workflows = {path: parse(read(path)) for path in cls.paths}
        cls.examples = {
            path: parse(read(path))
            for path in discover("examples")
            if "jobs" in parse(read(path))
        }
        cls.action = parse(read("action.yml"))

    def jobs(self):
        for path, workflow in self.workflows.items():
            for job_id, job in workflow["jobs"].items():
                yield path, workflow, job_id, job

    def test_yaml_documents_parse_and_are_mappings(self):
        self.assertTrue(self.paths, "no workflows found")
        for path in self.paths + discover("examples") + ["action.yml", ".yamllint.yml"]:
            with self.subTest(path=path):
                self.assertIsInstance(parse(read(path)), dict)

    def test_yaml_parser_rejects_invalid_documents(self):
        for text in (
            "name: one\nname: two\n",
            "jobs:\n  build:\n    runs-on: ubuntu-latest\n    runs-on: macos-latest\n",
            "jobs: [unclosed\n",
            "- just\n- a list\n",
            "",
            "name: one\n---\nname: two\n",
        ):
            with self.subTest(text=text), self.assertRaises(yaml.YAMLError):
                parse(text)
        self.assertEqual(parse("on:\n  push:\n")["on"], {"push": None})

    def test_workflows_have_names_triggers_and_jobs(self):
        for path, workflow in self.workflows.items():
            with self.subTest(path=path):
                self.assertTrue(nonempty(workflow.get("name")))
                events = triggers(workflow)
                self.assertTrue(events, "workflow needs at least one trigger")
                self.assertTrue(all(nonempty(event) for event in events))
                jobs = workflow.get("jobs")
                self.assertIsInstance(jobs, dict)
                self.assertTrue(jobs)
                for job_id, job in jobs.items():
                    self.assertRegex(job_id, r"^[A-Za-z_][A-Za-z0-9_-]*$")
                    self.assertIsInstance(job, dict)

    def test_jobs_and_steps_have_one_execution_mode(self):
        for path, _, job_id, job in self.jobs():
            with self.subTest(path=path, job=job_id):
                if "uses" in job:
                    self.assertNotIn("steps", job)
                    self.assertNotIn("runs-on", job)
                    self.assertRegex(job["uses"], r"\.github/workflows/[^/@]+\.ya?ml(?:@[^@\s]+)?$")
                    continue
                self.assertTrue(job.get("runs-on"), "job needs runs-on")
                steps = job.get("steps")
                self.assertIsInstance(steps, list)
                self.assertTrue(steps)
                ids = []
                for index, step in enumerate(steps):
                    self.assertIsInstance(step, dict)
                    self.assertEqual(
                        len({"run", "uses"} & set(step)), 1,
                        f"step {index} must define exactly one of run or uses",
                    )
                    if "run" in step:
                        self.assertTrue(nonempty(step["run"]))
                        self.assertNotIn("with", step)
                    if "with" in step:
                        self.assertIsInstance(step["with"], dict)
                    if "id" in step:
                        ids.append(step["id"])
                self.assertEqual(len(ids), len(set(ids)), "duplicate step ids")

    def test_workflows_declare_explicit_least_privilege_permissions(self):
        for path, workflow in self.workflows.items():
            with self.subTest(path=path):
                self.assertIn("permissions", workflow, "declare top-level permissions")
                declarations = [("workflow", workflow["permissions"])]
                declarations += [
                    (job_id, job["permissions"])
                    for job_id, job in workflow["jobs"].items()
                    if "permissions" in job
                ]
                for scope, permissions in declarations:
                    self.assertEqual(permission_errors(permissions), [], f"{path}: {scope}")
                    writes = {name for name, level in permissions.items() if level == "write"}
                    allowed = WRITE_PERMISSIONS.get(path, {}).get(scope, set())
                    self.assertLessEqual(writes, allowed, f"{path}: {scope} grants unexpected write access")

    def test_pull_request_workflows_use_restricted_triggers(self):
        for path, workflow in self.workflows.items():
            with self.subTest(path=path):
                self.assertNotIn("pull_request_target", triggers(workflow))
                if "pull_request" in triggers(workflow):
                    permissions = workflow.get("permissions")
                    self.assertEqual(permission_errors(permissions), [])
                    self.assertNotIn("write", permissions.values())

    def test_permission_validator_rejects_broad_permissions(self):
        for permissions in (None, "write-all", "read-all", {"contents": "admin"}, {"unknown": "read"}):
            with self.subTest(permissions=permissions):
                self.assertTrue(permission_errors(permissions))
        self.assertEqual(permission_errors({}), [])
        self.assertEqual(permission_errors({"contents": "read"}), [])

    def test_actions_and_workflows_are_pinned(self):
        checked = 0
        documents = dict(self.workflows)
        documents["action.yml"] = self.action
        for path, document in documents.items():
            for node in walk(document):
                if "uses" in node:
                    checked += 1
                    with self.subTest(path=path, uses=node["uses"]):
                        self.assertEqual(reference_errors(node["uses"]), [])

            lines = read(path).splitlines()

            def visit(node):
                if isinstance(node, yaml.MappingNode):
                    for key, value in node.value:
                        if key.value == "uses" and isinstance(value, yaml.ScalarNode):
                            reference = value.value
                            if not reference.startswith("./") and reference != ".":
                                line = lines[value.end_mark.line]
                                self.assertRegex(
                                    line[value.end_mark.column:], r"^\s*#\s*\S+",
                                    f"{path}:{value.end_mark.line + 1} pin needs a version comment",
                                )
                        visit(value)
                elif isinstance(node, yaml.SequenceNode):
                    for child in node.value:
                        visit(child)

            visit(yaml.compose(read(path), Loader=StrictLoader))
        self.assertGreater(checked, 0)

    def test_pinning_validator_rejects_mutable_or_missing_references(self):
        for reference in (
            "actions/checkout", "actions/checkout@v7", "actions/checkout@main",
            "actions/checkout@3d3c42e", "docker://alpine:latest",
            "./does-not-exist", "./../outside",
        ):
            with self.subTest(reference=reference):
                self.assertTrue(reference_errors(reference))
        self.assertEqual(reference_errors("./"), [])
        self.assertEqual(reference_errors("actions/checkout@" + "a" * 40), [])
        self.assertEqual(reference_errors("docker://alpine@sha256:" + "a" * 64), [])

    def test_examples_use_versioned_action_references(self):
        self.assertTrue(self.examples)
        for path, workflow in self.examples.items():
            for node in walk(workflow):
                if "uses" in node:
                    with self.subTest(path=path, uses=node["uses"]):
                        self.assertRegex(
                            node["uses"],
                            r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:/[^@\s]+)?@(?:v[0-9]+(?:\.[0-9]+){0,2}|[0-9a-f]{40})$",
                        )

    def test_workflow_job_dependencies_are_acyclic(self):
        for path, workflow in self.workflows.items():
            jobs = workflow["jobs"]
            visiting, visited = set(), set()

            def visit(job_id):
                self.assertIn(job_id, jobs, f"{path}: unknown dependency {job_id}")
                self.assertNotIn(job_id, visiting, f"{path}: dependency cycle at {job_id}")
                if job_id in visited:
                    return
                visiting.add(job_id)
                for dependency in needs(jobs[job_id]):
                    visit(dependency)
                visiting.remove(job_id)
                visited.add(job_id)

            for job_id in jobs:
                with self.subTest(path=path, job=job_id):
                    visit(job_id)

    def test_workflow_step_and_input_references_resolve(self):
        for path, workflow in self.workflows.items():
            events = triggers(workflow)
            declared = set(section(events.get("workflow_call"), "inputs")) | set(
                section(events.get("workflow_dispatch"), "inputs")
            )
            body = {key: value for key, value in workflow.items() if key != "on"}
            with self.subTest(path=path):
                self.assertEqual(refs(body, "inputs") - declared, set())
            for job_id, job in workflow["jobs"].items():
                seen = set()
                for step in job.get("steps", []):
                    with self.subTest(path=path, job=job_id, step=step.get("id") or step.get("name")):
                        for source, _ in step_refs(step):
                            self.assertIn(source, seen, f"unknown or forward step reference {source!r}")
                    if "id" in step:
                        seen.add(step["id"])
                for source, _ in step_refs(section(job, "outputs")):
                    with self.subTest(path=path, job=job_id, output_step=source):
                        self.assertIn(source, seen)

    def test_reusable_workflow_declarations_are_consistent(self):
        for path, workflow in self.workflows.items():
            with self.subTest(path=path):
                self.assertEqual(reusable_errors(workflow), [])

    def test_reusable_workflow_calls_match_local_contracts(self):
        for path, workflow in {**self.workflows, **self.examples}.items():
            jobs = section(workflow, "jobs")
            for job_id, job in jobs.items():
                with self.subTest(path=path, job=job_id):
                    if "uses" in job:
                        target = local_workflow(job["uses"])
                        if target is not None:
                            self.assertIn(target, self.workflows, f"missing called workflow {target}")
                            self.assertEqual(caller_errors(job, self.workflows[target]), [])
                    for dependency in needs(job):
                        if dependency not in jobs:
                            continue
                        target = local_workflow(jobs[dependency].get("uses"))
                        if target is not None and target in self.workflows:
                            outputs = section(triggers(self.workflows[target]).get("workflow_call"), "outputs")
                            for expression in expressions(job):
                                for used in re.findall(
                                    r"(?<![\w.-])needs\." + re.escape(dependency) + r"\.outputs\." + NAME,
                                    expression,
                                ):
                                    self.assertIn(used, outputs)

    @staticmethod
    def reusable_fixture():
        return parse("""
on:
  workflow_call:
    inputs:
      template:
        description: Template to render
        type: string
        required: true
      retries:
        type: number
        default: 2
      publish:
        type: boolean
        default: false
    outputs:
      result:
        description: Rendered file
        value: ${{ jobs.render.outputs.file }}
    secrets:
      token:
        description: Optional token
        required: false
jobs:
  render:
    runs-on: ubuntu-latest
    outputs:
      file: ${{ steps.build.outputs.file }}
    steps:
      - id: build
        run: echo ready
        env:
          TEMPLATE: ${{ inputs.template }}
          TOKEN: ${{ secrets.token }}
""")

    def test_reusable_workflow_fixture_is_valid(self):
        callee = self.reusable_fixture()
        self.assertEqual(reusable_errors(callee), [])
        self.assertEqual(caller_errors({"with": {"template": "welcome.md", "retries": 1}}, callee), [])
        self.assertEqual(caller_errors({"with": {"template": "welcome.md"}, "secrets": "inherit"}, callee), [])

    def test_reusable_workflow_validator_detects_inconsistent_declarations(self):
        mutations = [
            lambda w: w["on"]["workflow_call"]["inputs"]["retries"].update(default="two"),
            lambda w: w["on"]["workflow_call"]["inputs"]["retries"].update(default=True),
            lambda w: w["on"]["workflow_call"]["inputs"]["template"].update(type="array"),
            lambda w: w["on"]["workflow_call"]["inputs"]["template"].update(required="yes"),
            lambda w: w["jobs"]["render"]["steps"][0]["env"].update(TEMPLATE="${{ inputs.missing }}"),
            lambda w: w["jobs"]["render"]["steps"][0]["env"].update(TOKEN="${{ secrets.missing }}"),
            lambda w: w["on"]["workflow_call"]["outputs"]["result"].update(value="${{ jobs.render.outputs.missing }}"),
            lambda w: w["on"]["workflow_call"]["outputs"]["result"].update(value="${{ jobs.missing.outputs.file }}"),
            lambda w: w["on"]["workflow_call"]["outputs"]["result"].pop("value"),
        ]
        for index, mutate in enumerate(mutations):
            workflow = copy.deepcopy(self.reusable_fixture())
            mutate(workflow)
            with self.subTest(mutation=index):
                self.assertTrue(reusable_errors(workflow))

    def test_reusable_workflow_validator_detects_invalid_calls(self):
        callee = self.reusable_fixture()
        for caller in (
            {},
            {"with": {"template": "welcome.md", "unknown": "x"}},
            {"with": {"template": "welcome.md", "publish": "false"}},
            {"with": {"template": "welcome.md"}, "secrets": {"unknown": "x"}},
        ):
            with self.subTest(caller=caller):
                self.assertTrue(caller_errors(caller, callee))
        self.assertTrue(caller_errors({}, {"on": "push", "jobs": {}}))

    def test_composite_action_metadata(self):
        action = self.action
        self.assertTrue(nonempty(action.get("name")))
        self.assertTrue(nonempty(action.get("description")))
        self.assertEqual(section(action, "runs").get("using"), "composite")
        self.assertIsInstance(action["runs"].get("steps"), list)
        self.assertTrue(action["runs"]["steps"])
        branding = action.get("branding", {})
        self.assertIsInstance(branding, dict)
        for key in branding:
            self.assertIn(key, {"icon", "color"})
            self.assertTrue(nonempty(branding[key]))

    def test_composite_action_inputs(self):
        inputs = self.action.get("inputs")
        self.assertIsInstance(inputs, dict)
        self.assertTrue(inputs)
        lowered = [name.lower() for name in inputs]
        self.assertEqual(len(lowered), len(set(lowered)), "input names are case-insensitive")
        for name, spec in inputs.items():
            with self.subTest(input=name):
                self.assertRegex(name, r"^[a-z][a-z0-9-]*$")
                self.assertIsInstance(spec, dict)
                self.assertLessEqual(set(spec), {"description", "required", "default", "deprecationMessage"})
                self.assertTrue(nonempty(spec.get("description")))
                self.assertIsInstance(spec.get("required"), bool)
                self.assertIn("default", spec)
                self.assertIsInstance(spec["default"], str)
        used = refs(self.action["runs"], "inputs") | refs(section(self.action, "outputs"), "inputs")
        self.assertEqual(used, set(inputs), "declared and used action inputs differ")

    def test_composite_action_steps_and_script_paths(self):
        seen = set()
        for index, step in enumerate(self.action["runs"]["steps"]):
            with self.subTest(step=step.get("name", index)):
                self.assertIsInstance(step, dict)
                self.assertEqual(len({"run", "uses"} & set(step)), 1)
                if "run" in step:
                    self.assertTrue(nonempty(step["run"]))
                    self.assertTrue(nonempty(step.get("shell")), "composite run steps need a shell")
                    self.assertNotIn("with", step)
                if "id" in step:
                    self.assertNotIn(step["id"], seen, "duplicate step id")
                for source, _ in step_refs(step):
                    self.assertIn(source, seen, f"unknown or forward step reference {source!r}")
                if "id" in step:
                    seen.add(step["id"])
                content = "\n".join(strings(step))
                scripts = re.findall(
                    r"(?:\${?GITHUB_ACTION_PATH}?)/([\w./-]+)",
                    content,
                )
                for script in scripts:
                    self.assertTrue((ROOT / script).is_file(), f"missing action file {script}")

    def test_composite_action_outputs(self):
        steps = {
            step["id"]: step
            for step in self.action["runs"]["steps"]
            if "id" in step
        }
        outputs = self.action.get("outputs")
        self.assertIsInstance(outputs, dict)
        self.assertTrue(outputs)
        for name, spec in outputs.items():
            with self.subTest(output=name):
                self.assertIsInstance(spec, dict)
                self.assertTrue(nonempty(spec.get("description")))
                self.assertTrue(nonempty(spec.get("value")))
                references = step_refs(spec["value"])
                self.assertTrue(references, "output must come from a composite step")
                for source, output in references:
                    self.assertIn(source, steps)
                    step = steps[source]
                    if "run" in step and output is not None:
                        script = step["run"]
                        contents = [script]
                        for relative in re.findall(r"\$GITHUB_ACTION_PATH/([\w./-]+)", script):
                            contents.append(read(relative))
                        self.assertTrue(
                            any(output in text for text in contents),
                            f"step {source!r} does not produce output {output!r}",
                        )

    def test_comment_step_loads_an_existing_script(self):
        found = []
        for step in self.action["runs"]["steps"]:
            script = section(step, "with").get("script", "")
            for parts in re.findall(r"path\.join\(\s*process\.env\.ACTION_PATH\s*,(.*?)\)", script):
                relative = "/".join(re.findall(r"['\"]([^'\"]+)['\"]", parts))
                found.append(relative)
                self.assertTrue((ROOT / relative).is_file(), relative)
        self.assertIn("scripts/pr-comment.js", found)

    def test_callers_use_declared_composite_action_inputs_and_outputs(self):
        checked = 0
        for path, workflow in {**self.workflows, **self.examples}.items():
            for job_id, job in section(workflow, "jobs").items():
                local_steps = {}
                for step in job.get("steps", []):
                    action = action_for(step.get("uses"))
                    if action is None:
                        continue
                    checked += 1
                    with self.subTest(path=path, job=job_id, uses=step["uses"]):
                        passed = section(step, "with")
                        declared = section(action, "inputs")
                        self.assertEqual(set(passed) - set(declared), set(), "unknown action inputs")
                        required = {
                            name for name, spec in declared.items()
                            if spec.get("required") and "default" not in spec
                        }
                        self.assertEqual(required - set(passed), set(), "missing required action inputs")
                    if "id" in step:
                        local_steps[step["id"]] = action
                for source, output in step_refs(job):
                    if source in local_steps and output is not None:
                        with self.subTest(path=path, job=job_id, output=output):
                            self.assertIn(output, section(local_steps[source], "outputs"))
        self.assertGreater(checked, 0)


if __name__ == "__main__":
    unittest.main()
