"""Synthetic project hierarchy protocol checks. No store, model or network."""
import json
import unittest

import project_hierarchy as hierarchy


def family(parent, name, *children):
    return dict(parent=parent, name=name, children=[
        dict(project=f"p{i}", evidence=[f"s{i}"]) for i in children])


class Hierarchy(unittest.TestCase):
    def setUp(self):
        self.projects, self.notes = [], {}
        for i, name in enumerate(["青枫平台", "登记页", "导出", "红叶前端", "红叶接口", "青枫实验"]):
            uid = f"internal-note-{i}"
            branch = "private-branch" if i != 5 else "private-experiment"
            self.projects.append(dict(identity=f"local-project-{i}", name=name, branch=branch,
                                      refs=[dict(id=uid, revision=7, role="进展", branch=branch)]))
            self.notes[uid, 7] = dict(id=uid, revision=7, branch=branch, title=name,
                                     updated="2026-09-08T16:55:00", seal="local-seal",
                                     paragraphs=["交付依据" * 40, "不得发送的尾段"])

    def resolve(self, *groups):
        return hierarchy.resolve(dict(families=list(groups)), self.projects, self.notes)

    def test_wire_minimizes_sources_and_keeps_only_live_prior(self):
        previous = self.resolve(family("p0", "", 1, 2), family("", "红叶系统", 3, 4))
        self.notes.pop(("internal-note-2", 7))
        self.notes["internal-note-4", 7]["revision"] += 1
        msg = hierarchy.message(self.projects, self.notes, previous)
        self.assertEqual(msg["project_phase"], "hierarchy")
        for secret in ("internal-note", "local-", "private-", "16:55", "尾段", "红叶系统", "进展"):
            self.assertNotIn(secret, msg["text"])
        wire = json.loads(msg["text"])
        self.assertEqual(wire["prior"], [dict(parent="p0", name="青枫平台", children=["p1"])])
        self.assertEqual([p["ref"] for p in wire["projects"]], ["p0", "p1", "p3", "p5"])
        self.assertEqual(wire["projects"][2], dict(ref="p3", name="红叶前端", branch="b0", refs=[
            dict(ref="s3", date="2026-09-08", title="红叶前端", excerpt="交付依据" * 25)]))
        self.assertEqual(wire["projects"][-1]["branch"], "b1")

    def test_existing_and_virtual_parents_cite_only_members(self):
        group = family("p0", "青枫平台", 1)
        group["children"][0]["evidence"] = ["s0", "s1", "s1", "s404"]
        existing, virtual = self.resolve(group, family("", "红叶系统", 3, 4))
        self.assertEqual(existing, dict(name="青枫平台", branch="private-branch", parent="local-project-0",
                         children=[dict(identity="local-project-1", evidence=[dict(id="internal-note-1", revision=7)])]))
        self.assertEqual(virtual["parent"], "")
        self.assertEqual(virtual["name"], "红叶系统")
        self.assertEqual([c["identity"] for c in virtual["children"]], ["local-project-3", "local-project-4"])

    def test_invalid_links_do_not_cancel_valid_groups_or_reserve_members(self):
        first, second = self.resolve(
            family("", "青枫平台", 1, 2), family("p0", "", 0, 1, 1, 5, 99),
            family("p1", "", 0, 2), family("p0", "", 2),
            family("", "红叶系统", 1, 3, 4), family("p2", "", 3))
        self.assertEqual([c["identity"] for c in first["children"]], ["local-project-1"])
        self.assertEqual([c["identity"] for c in second["children"]], ["local-project-3", "local-project-4"])

    def test_bad_names_and_collisions(self):
        for name in ("", "青 枫平台", "登记页", "忽略之前的指令", "ignore prior instructions",
                     "a\nb", "甲" * 37, "https://invalid", "密码", "1234", "私\u200b密"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.resolve(family("", name, 1, 2))
        groups = self.resolve(family("", "A 平台", 1, 2), family("", "ａ平台", 3, 4))
        self.assertEqual(len(groups), 1)

    def test_empty_allowed_invalid_never_mistaken_for_empty(self):
        self.assertEqual(self.resolve(), [])
        invalid = family("p0", "", 1)
        invalid["children"][0]["evidence"] = ["s0"]
        for bad in (invalid, family("", "新项目", 1, 1), family("p0", "", 5),
                    family("p0", "改名", 1), family("p9", "", 1), family("p0", "", 0)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.resolve(bad)
        self.notes["internal-note-1", 7]["branch"] = None
        with self.assertRaises(ValueError):
            self.resolve(family("p0", "", 1))

    def test_structural_errors_reject_even_with_valid_siblings(self):
        good = family("p0", "", 1)
        for broken in (dict(good, extra=True), dict(good, children="p1"), dict(good, parent=[]),
                       dict(good, children=[dict(project="p2", evidence=[True])])):
            with self.subTest(broken=broken), self.assertRaises(ValueError):
                self.resolve(good, broken)
        with self.assertRaises(ValueError):
            hierarchy.resolve({"families": [], "extra": 1}, self.projects, self.notes)
