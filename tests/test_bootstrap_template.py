"""Security properties of the one-time CloudFormation bootstrap. It is the only
thing created outside CI, so its trust and permissions are checked on every run."""

from pathlib import Path

import pytest
import yaml

TEMPLATE = Path(__file__).resolve().parent.parent / "cloudformation" / "bootstrap.yaml"


class Loader(yaml.SafeLoader):
    pass


def _tag(loader, suffix, node):
    key = "Ref" if suffix == "Ref" else f"Fn::{suffix}"  # !Sub is {"Fn::Sub": ...}
    if isinstance(node, yaml.ScalarNode):
        return {key: loader.construct_scalar(node)}
    if isinstance(node, yaml.SequenceNode):
        return {key: loader.construct_sequence(node, deep=True)}
    return {key: loader.construct_mapping(node, deep=True)}


Loader.add_multi_constructor("!", _tag)


@pytest.fixture(scope="module")
def template():
    return yaml.load(TEMPLATE.read_text(), Loader=Loader)


def statements(role):
    (policy,) = role["Properties"]["Policies"]
    return {s["Sid"]: s for s in policy["PolicyDocument"]["Statement"]}


def as_list(value):
    return value if isinstance(value, list) else [value]


def test_exactly_the_five_expected_iam_objects(template):
    kinds = sorted(r["Type"] for r in template["Resources"].values())
    assert kinds == ["AWS::IAM::ManagedPolicy", "AWS::IAM::Role", "AWS::IAM::Role"]
    assert sum(len(r["Properties"].get("Policies", [])) for r in template["Resources"].values()) == 2


def test_deploy_role_trusts_only_the_environment(template):
    (statement,) = template["Resources"]["DeployRole"]["Properties"]["AssumeRolePolicyDocument"]["Statement"]
    assert statement["Action"] == "sts:AssumeRoleWithWebIdentity"
    condition = statement["Condition"]
    assert set(condition) == {"StringEquals"}, "exact match only, never StringLike"
    assert condition["StringEquals"]["token.actions.githubusercontent.com:sub"] == {"Fn::Sub": "${GitHubSubjectPrefix}:environment:${Environment}"}
    assert condition["StringEquals"]["token.actions.githubusercontent.com:aud"] == "sts.amazonaws.com"


def test_plan_role_trusts_only_pull_requests(template):
    (statement,) = template["Resources"]["PlanRole"]["Properties"]["AssumeRolePolicyDocument"]["Statement"]
    assert set(statement["Condition"]) == {"StringEquals"}
    assert statement["Condition"]["StringEquals"]["token.actions.githubusercontent.com:sub"] == {"Fn::Sub": "${GitHubSubjectPrefix}:pull_request"}


def test_roles_can_only_be_created_with_the_boundary(template):
    s = statements(template["Resources"]["DeployRole"])["RolesWithBoundary"]
    assert set(s["Action"]) == {"iam:CreateRole", "iam:PutRolePolicy", "iam:PutRolePermissionsBoundary"}
    assert s["Condition"]["StringEquals"]["iam:PermissionsBoundary"]["Fn::Sub"].endswith("policy/${AppName}-${Environment}-boundary")
    assert s["Resource"]["Fn::Sub"].endswith("role/${AppName}-${Environment}-fn-*")


def test_deploy_role_cannot_touch_ci_roles_or_the_boundary(template):
    deploy = statements(template["Resources"]["DeployRole"])
    deny = deploy["DenyCiRolesAndBoundary"]
    assert deny["Effect"] == "Deny" and deny["Action"] == "iam:*"
    targets = [r["Fn::Sub"] for r in deny["Resource"]]
    assert any("-github-*" in t for t in targets) and any(t.endswith("-boundary") for t in targets)
    assert set(deploy["DenyBoundaryRemoval"]["Action"]) == {"iam:DeleteRolePermissionsBoundary", "iam:CreatePolicyVersion", "iam:SetDefaultPolicyVersion"}


def test_no_wildcard_resource_outside_read_only_list_calls(template):
    for name in ("DeployRole", "PlanRole"):
        for sid, s in statements(template["Resources"][name]).items():
            if s["Resource"] == "*" and s["Effect"] == "Allow":
                actions = as_list(s["Action"])
                assert all(a.split(":")[1].startswith(("List", "Describe", "GetCallerIdentity")) for a in actions), (name, sid, actions)


def test_plan_role_is_read_only_and_cannot_write_state(template):
    for sid, s in statements(template["Resources"]["PlanRole"]).items():
        for action in as_list(s["Action"]):
            verb = action.split(":")[1]
            read_only = verb.startswith(("Get", "List", "Describe")) or action == "apigateway:GET"  # GET is the HTTP verb
            assert read_only, f"{sid}: {action} is not read-only"


def test_boundary_covers_what_the_lambda_roles_need(template):
    boundary = {s["Sid"]: s for s in template["Resources"]["Boundary"]["Properties"]["PolicyDocument"]["Statement"]}
    assert set(boundary["Scores"]["Action"]) == {"dynamodb:PutItem", "dynamodb:Query"}
    assert set(boundary["Logs"]["Action"]) == {"logs:CreateLogStream", "logs:PutLogEvents"}
    assert not any("iam" in a or "sts" in a for s in boundary.values() for a in as_list(s["Action"]))


def test_passing_roles_is_limited_to_lambda(template):
    s = statements(template["Resources"]["DeployRole"])["PassRoles"]
    assert s["Condition"]["StringEquals"]["iam:PassedToService"] == "lambda.amazonaws.com"


def test_names_match_what_terraform_and_the_ci_expect(template):
    names = {k: v["Properties"].get("RoleName") or v["Properties"].get("ManagedPolicyName") for k, v in template["Resources"].items()}
    assert names["DeployRole"] == {"Fn::Sub": "${AppName}-${Environment}-github-deploy"}
    assert names["PlanRole"] == {"Fn::Sub": "${AppName}-${Environment}-github-plan"}
    assert names["Boundary"] == {"Fn::Sub": "${AppName}-${Environment}-boundary"}
    setup = (TEMPLATE.parent.parent / "scripts" / "github_setup.sh").read_text()
    assert '$prefix-github-deploy' in setup and '$prefix-github-plan' in setup
    main_tf = (TEMPLATE.parent.parent / "terraform" / "main" / "main.tf").read_text()
    assert '"arn:${local.partition}:iam::${var.aws_account_id}:policy/${local.prefix}-boundary"' in main_tf
