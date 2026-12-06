"""The table and user pool hold every recipe and account; these keep them from being lost."""

from recipe_stack_helpers import template


def test_table_and_user_pool_are_retained():
    t = template()
    for resource_type in ("AWS::DynamoDB::GlobalTable", "AWS::Cognito::UserPool"):
        resources = t.find_resources(resource_type)
        assert len(resources) == 1, resource_type
        resource = next(iter(resources.values()))
        assert resource["DeletionPolicy"] == "Retain", resource_type
        assert resource["UpdateReplacePolicy"] == "Retain", resource_type


def table_replica():
    table = next(iter(template().find_resources("AWS::DynamoDB::GlobalTable").values()))["Properties"]
    (replica,) = table["Replicas"]  # one copy, in the project's Region
    return replica


# Both were first turned on by hand in the console. They live here now, so a new or
# replaced table (a beta stack, a key change) starts out protected too.
def test_table_keeps_35_days_of_point_in_time_backups():
    assert table_replica().get("PointInTimeRecoverySpecification") == {
        "PointInTimeRecoveryEnabled": True, "RecoveryPeriodInDays": 35}


def test_table_cannot_be_deleted_by_accident():
    assert table_replica().get("DeletionProtectionEnabled") is True


def test_table_indexes_match_what_the_api_queries():
    # backend/recipe_api/main.py queries these by name. CloudFormation can add only one
    # index per deploy, so a change here should add (or remove) a single index at a time.
    table = next(iter(template().find_resources("AWS::DynamoDB::GlobalTable").values()))["Properties"]
    indexes = {i["IndexName"]: [(k["AttributeName"], k["KeyType"]) for k in i["KeySchema"]]
               for i in table["GlobalSecondaryIndexes"]}
    assert indexes == {
        "gsi1": [("gsi1pk", "HASH"), ("gsi1sk", "RANGE")],
        "byAuthor": [("authorId", "HASH"), ("createdAt", "RANGE")],
    }
