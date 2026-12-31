"""Offline release-gate tests for the exact repository and Pages allowlists."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import unittest
from tempfile import TemporaryDirectory
from unittest.mock import patch

import publish

BLS = 'https://www.bls.gov/schedule/news_release/cpi.htm'
BEA = 'https://www.bea.gov/news/schedule/calendar.ics'
ICS = b'''BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:cpi-test\r\nDTSTART:20270113T133000Z\r\nSUMMARY:Consumer Price Index\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n'''
HTML = b'<table><tr><th>Reference Month</th><th>Release Date</th><th>Release Time</th></tr><tr><td>December 2026</td><td>Jan. 14, 2027</td><td>08:30 AM</td></tr></table>'


class Release(unittest.TestCase):
    def test_allowlists(self):
        publish.verify(publish.ROOT/'public')
        if os.environ.get('GITHUB_ACTIONS') == 'true':
            tracked = subprocess.check_output(['git','ls-files','-z'],cwd=publish.ROOT).decode()
            self.assertEqual(set(tracked.split('\0'))-{''},publish.REPO_FILES)
        for bad in ('http://www.bls.gov/schedule/a','https://bla.bls.gov/schedule/a',
                    'https://www.bls.gov@localhost/schedule/a','https://www.bls.gov/schedule/../x',
                    'https://www.bls.gov/schedule/a?key=secret'):
            with self.assertRaises(ValueError):publish.url(bad)
        class Redirect:
            is_redirect=True
            headers={'Location':'https://invalid.example/schedule/other'}
            def __enter__(self):return self
            def __exit__(self,*args):pass
        with patch.object(publish.requests,'get',return_value=Redirect()) as get:
            with self.assertRaises(ValueError):publish.fetch(BLS)
            self.assertEqual(get.call_count,1)

    def test_refresh_project_and_preserve_outage(self):
        with TemporaryDirectory() as temp:
            public=Path(temp)/'public'
            shutil.copytree(publish.ROOT/'public',public)
            original=json.loads((public/'official-schedule.json').read_bytes())
            def offline(url):
                raise RuntimeError('fixture confidential diagnostic C:/private/file')
            def by_uid(data):return {e['uid']:e for e in data['events']}
            with patch.object(publish.producer,'NOW',__import__('datetime').datetime.fromisoformat('2026-12-31T00:00:00+00:00')):
                failed=publish.run(public,offline)
            self.assertEqual(failed['refreshState'],'failed')
            self.assertEqual(set(by_uid(original)),set(by_uid(failed)))
            self.assertEqual(by_uid(failed)['bls:cpi:2027-01']['status'],'source_failed')
            self.assertNotIn('confidential diagnostic',(public/'official-schedule.json').read_text(encoding='utf-8'))
            self.assertIn('來源失效',(public/'index.html').read_text(encoding='utf-8'))
            publish.verify(public)

            def fallback(url):
                if url == BLS:return HTML
                if url.endswith('/icalendar'):
                    return f'<a href="{BEA}">iCalendar subscribe</a>'.encode()
                if url == BEA:
                    return ICS.replace(b'Consumer Price Index',b'Personal Income and Outlays')
                return offline(url)
            updated=publish.run(public,fallback)
            cpi=by_uid(updated)['bls:cpi:2027-01']
            self.assertEqual(cpi['date'],'2027-01-14')
            self.assertEqual(cpi['referencePeriod'],'2026-12')
            self.assertEqual(cpi['status'],'official_bls_published_schedule_verified')
            self.assertEqual(by_uid(updated)['bea:pce:2027-01']['status'],'official_feed_proposed')
            self.assertIn(cpi['date'],(public/'index.html').read_text(encoding='utf-8'))
            publish.verify(public)

    def test_cancellation_and_private_fields(self):
        normal=list(publish.producer.ics_events(ICS,'BLS',BLS))
        self.assertEqual(len(normal),1)
        self.assertTrue(re.fullmatch('[0-9a-f]{64}',normal[0]['sourceEventUid']))
        sparse=(b'BEGIN:VCALENDAR\r\nVERSION:2.0\r\nMETHOD:CANCEL\r\nBEGIN:VEVENT\r\n'
                b'UID:cpi-test\r\nSTATUS:CANCELLED\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n')
        cancelled=list(publish.producer.ics_events(sparse,'BLS',BLS,normal))[0]
        self.assertEqual(cancelled['status'],'official_schedule_cancelled')
        cancelled['privateNote']='private string'
        self.assertNotIn('privateNote',publish.event(cancelled))


if __name__=='__main__':
    unittest.main(verbosity=2)
