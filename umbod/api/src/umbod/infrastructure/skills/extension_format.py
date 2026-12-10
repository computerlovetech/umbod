from fastmcp.skills import Skill as ExtensionSkill

from umbod.core.skills import Skill


def to_extension_skill(skill: Skill) -> ExtensionSkill:
    files = {file.path: file.content for file in skill.files}
    files["SKILL.md"] = skill.skill_md
    if "_manifest" in files:
        raise ValueError("The skill extension reserves the _manifest path")
    return ExtensionSkill.from_files(files)
