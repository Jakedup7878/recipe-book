"""The Bedrock guardrail that backend/recipe_api/moderation.py checks text with before it's saved."""

from recipe_stack_helpers import template


def test_content_guardrail_stays_in_the_region_and_only_the_api_uses_it():
    t = template()
    (guardrail,) = t.find_resources("AWS::Bedrock::Guardrail").values()
    props = guardrail["Properties"]
    # STANDARD tier (or a cross-Region profile) would send text to other Regions.
    assert props["ContentPolicyConfig"]["ContentFiltersTierConfig"] == {"TierName": "CLASSIC"}
    assert "CrossRegionConfig" not in props
    filters = {f["Type"]: f["InputStrength"] for f in props["ContentPolicyConfig"]["FiltersConfig"]}
    assert filters == {"HATE": "HIGH", "INSULTS": "MEDIUM", "SEXUAL": "HIGH", "VIOLENCE": "MEDIUM",
                       "MISCONDUCT": "MEDIUM"}
    assert props["WordPolicyConfig"]["ManagedWordListsConfig"] == [{"Type": "PROFANITY"}]
    # Named per stack, so a second copy (a beta stack) gets its own.
    assert props["Name"] == "RecipeBook-content"

    (logical_id,) = t.find_resources("AWS::Bedrock::Guardrail")
    api = next(r for r in t.find_resources("AWS::Lambda::Function").values()
               if r["Properties"].get("Handler") == "main.handler")["Properties"]
    assert api["Environment"]["Variables"]["GUARDRAIL_ID"] == {"Fn::GetAtt": [logical_id, "GuardrailId"]}
    assert api["Environment"]["Variables"]["GUARDRAIL_VERSION"] == "DRAFT"
    assert api["Timeout"] == 15
    statements = [s for p in t.find_resources("AWS::IAM::Policy").values()
                  for s in p["Properties"]["PolicyDocument"]["Statement"] if "bedrock:ApplyGuardrail" in str(s)]
    assert statements == [{"Action": "bedrock:ApplyGuardrail", "Effect": "Allow",
                           "Resource": {"Fn::GetAtt": [logical_id, "GuardrailArn"]}}]
