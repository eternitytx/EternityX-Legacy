"""Never package extra credentials, a user directory or a local integration profile."""
import json
from pathlib import Path
import secrets
import shutil
import tempfile
from unittest import TestCase, skipUnless
from unittest.mock import patch
from mac import build_private_kit as builder


class PrivateLayout(TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.input, self.out = folder / 'in', folder / 'kit'
        for root in (self.input, self.out):
            root.mkdir(mode=0o700)
        self.meta = dict(member="tester", project="lab", client="Mac", display="合成人物", probe="合成记录")
        self.key = 'rka_' + secrets.token_urlsafe(33)
        self.code = secrets.token_hex(32)
        for name, value in [('identity.json', json.dumps(self.meta)), ('Recall.key', self.key),
                            ('activation.code', self.code), ('another.json', 'unrelated')]:
            builder.atomic(self.input / name, value)

    @skipUnless(Path('/bin/zsh').exists(), 'macOS shell')
    def test_strict_layout_does_not_export_unrelated_files_or_inline_secrets(self):
        builder.bundle(self.input, self.out, "https://studio.example.invalid")
        for path in self.out.rglob('*'):
            self.assertNotEqual(path.name, 'another.json')
            if path.is_file() and path.name not in ('Recall.key', 'activation.code'):
                data = path.read_text()
                self.assertNotIn(self.key, data)
                self.assertNotIn(self.code, data)
        for path in self.out.glob('*.command'):
            self.assertEqual(path.stat().st_mode & 0o777, 0o700)
        copy = self.out.parent / 'copy'
        shutil.copytree(self.out, copy)
        self.assertGreaterEqual(builder.matches(self.out, copy), 17)
        (copy/'工具/activation.code').write_text("changed")
        with self.assertRaises(builder.SetupError):
            builder.matches(self.out, copy)

    def test_no_replace_and_no_password_in_delivery_folder(self):
        with patch.object(builder.subprocess, 'run') as execute:
            with self.assertRaises(builder.SetupError):
                builder.build(self.input, self.out/'kit.dmg', self.out/'password.txt')
            builder.atomic(self.out/'kit.dmg', 'old')
            with self.assertRaises(builder.SetupError):
                builder.build(self.input, self.out/'kit.dmg', self.input/'password.txt')
            self.assertEqual((self.out/'kit.dmg').read_text(), 'old')
            execute.assert_not_called()
