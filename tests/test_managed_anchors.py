from unittest import TestCase

import managed_evidence


class ManagedAnchors(TestCase):
    def test_echo_requires_unmodified_value_and_full_source_quote(self):
        body = "月报的默认语言为英文"
        note = dict(kind="preference", title="月报的默认语言", body=body, event={"source":"learning"},
                    record=None, id="1"*32, revision=1)
        def anchored(value, quote=body):
            item = dict(kind=note["kind"],title=note["title"],body=value,
                        evidence=[dict(source=1,quote=quote)])
            return managed_evidence.assess(dict(proposals=[item]),"organize",[note],[(0,len(body))],"semantic")
        result,_ = anchored(body+"。")
        self.assertEqual(result,[dict(kind="preference",anchors=[[0,0,len(body)]])])
        for value in ("月报的默认语言不是英文","月报的默认语言为中文","年报的默认语言为英文"):
            with self.assertRaises(ValueError):
                anchored(value)
        with self.assertRaises(ValueError):
            anchored(body,quote="月报的默认语言")
