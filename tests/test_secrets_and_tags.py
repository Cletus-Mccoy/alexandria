from chat_archive.model import Conversation, Message
from chat_archive.secrets import mask
from chat_archive.tags import load_rules, tag_conversation

# Built from parts so this test file itself does not look like it holds secrets.
OPENAI = "sk-" + "proj-" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4"
GITHUB = "ghp_" + "a" * 36
AWS = "AKIA" + "ABCDEFGHIJKLMNOP"
PEM = "-----BEGIN OPENSSH PRIVATE KEY-----\nabc\n-----END OPENSSH PRIVATE KEY-----"


def test_masks_known_key_formats():
    for secret, kind in ((OPENAI, "openai-key"), (GITHUB, "github-token"), (AWS, "aws-key"), (PEM, "private-key")):
        text, found = mask(f"before {secret} after")
        assert secret not in text and f"[masked:{kind}]" in text and found == [kind], (kind, text)


def test_masks_assignments_but_keeps_the_key_name():
    text, found = mask("DB_PASSWORD=hunter2hunter2 and api_key: 'abcdef123456'")
    assert "hunter2hunter2" not in text and "abcdef123456" not in text
    assert "DB_PASSWORD=" in text and found.count("assignment") == 2


def test_leaves_placeholders_and_references_alone():
    for line in ("password: changeme", "token=${TOKEN}", "secret: /run/secrets/db", "password = ********"):
        assert mask(line) == (line, [])


def test_masks_credentials_in_urls():
    text, found = mask("postgresql://app:s3cretpass@db:5432/x")
    assert "s3cretpass" not in text and text.startswith("postgresql://app:[masked:url-credentials]@db") and found == ["url-credentials"]


def test_tag_rules(tmp_path):
    rules_file = tmp_path / "rules.yml"
    rules_file.write_text("client:acme:\n  any: [acme, 'plant three']\ntopic:homelab:\n  projects: [homelab]\n")
    rules = load_rules(str(rules_file))
    conv = Conversation(source="x", external_id="1", title="Planning", created_at=None, updated_at=None,
                        project="/home/me/homelab-inventory",
                        messages=[Message(role="user", kind="text", text="numbers from Plant Three please")])
    assert tag_conversation(conv, rules) == ["client:acme", "topic:homelab"]
    conv.messages[0].text = "acmeville is a different word"
    conv.project = None
    assert tag_conversation(conv, rules) == []
