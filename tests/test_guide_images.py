"""Guide image storage and validation against a real SQLite store, no HTTP layer."""
import asyncio
import base64
import io
import time
import unittest
from unittest.mock import patch

import helper.guide_images as guide_images
from helper.guide_images import (MAX_BYTES, MAX_COUNT, MAX_TOTAL_BYTES, PENDING_TTL_SECONDS, GuideImages, GuideStep,
                                 document_has_steps, image_references)
from helper.store import Store
from PIL import Image


class Body:
    """The one method upload() needs of a request."""

    def __init__(self, body):
        self._body = body

    async def body(self):
        return self._body


def encode(fmt='PNG', size=(4, 3), color=(200, 30, 30), mode='RGB', **options):
    buffer = io.BytesIO()
    Image.new(mode, size, color).save(buffer, format=fmt, **options)
    return buffer.getvalue()


def animated(fmt, frames=3):
    buffer = io.BytesIO()
    images = [Image.new('RGB', (4, 4), (i * 60, 0, 0)) for i in range(frames)]
    images[0].save(buffer, format=fmt, save_all=True, append_images=images[1:])
    return buffer.getvalue()


def decode(src):
    image = Image.open(io.BytesIO(base64.b64decode(src.split('base64,')[1])))
    image.load()
    return image


class GuideStepValidationTests(unittest.TestCase):
    def step(self, **changes):
        return {'kind': 'step', 'title': '标题', 'text': '说明', 'image': '', 'caption': ''} | changes

    def valid(self, **changes):
        return GuideStep.model_validate(self.step(**changes))

    def invalid(self, **changes):
        try:
            GuideStep.model_validate(self.step(**changes))
        except Exception:
            return True
        return False

    def test_shape_and_defaults(self):
        step = self.valid()
        self.assertEqual(step.model_dump(), self.step())
        minimal = GuideStep.model_validate({'kind': 'step', 'title': 't', 'text': 'x'})
        self.assertEqual(minimal.model_dump(), self.step(title='t', text='x'))
        image_only = GuideStep.model_validate({'kind': 'step', 'title': 't', 'image': 'builtin:keys'})
        self.assertEqual(image_only.text, '')
        self.assertTrue(self.invalid(kind='block'))  # the kind is what makes it a step
        for missing in ('kind', 'title'):
            body = self.step()
            del body[missing]
            with self.assertRaises(Exception):
                GuideStep.model_validate(body)
        self.assertTrue(self.invalid(extra=1))
        self.assertTrue(self.invalid(kind={'x': 1}))

    def test_title_text_and_caption_limits(self):
        self.assertTrue(self.invalid(title=''))
        self.assertTrue(self.invalid(title='   '))
        self.assertTrue(self.invalid(title=' \n '))
        self.assertFalse(self.invalid(title='x' * 60))
        self.assertEqual(self.valid(title=' x ').title, 'x')
        self.assertTrue(self.invalid(title='x' * 61))
        for bad in ('a\nb', 'a\tb', 'a\x00b', 'a' + chr(0x200B) + 'b'):
            self.assertTrue(self.invalid(title=bad))
        self.assertTrue(self.invalid(text='x' * 2001))
        self.assertTrue(self.invalid(caption='x' * 201))
        for field in ('text', 'caption'):
            self.assertTrue(self.invalid(**{field: 'a\x00b'}))
            self.assertTrue(self.invalid(**{field: 'a\rb'}))
            step = self.valid(**{field: 'a\r\nb'})
            self.assertEqual(getattr(step, field), 'a\nb')

    def test_image_references(self):
        for slug in ('keys', 'topup', 'redeem', 'status', 'models', 'errors', 'error-detail', 'claude', 'codex',
                     'gemini', 'opencode'):
            self.assertFalse(self.invalid(image='builtin:' + slug), slug)
        self.assertFalse(self.invalid(image='a' * 32))
        self.assertFalse(self.invalid(image='0123456789abcdef' * 2))
        for bad in ('builtin:unknown', 'builtin:', 'builtin:KEYS', 'builtin:keys ', ' builtin:keys',
                    '/_helper/static/guides/keys.webp', '../keys', 'https://x.test/a.png', 'data:image/png;base64,x',
                    'g' * 32, 'A' * 32, 'a' * 31, 'a' * 33, 5, None, True):
            self.assertTrue(self.invalid(image=bad), repr(bad))

    def test_a_step_needs_text_or_an_image(self):
        self.assertTrue(self.invalid(text='', image=''))
        self.assertTrue(self.invalid(text=' \n\t ', image=''))
        self.assertFalse(self.invalid(text='', image='builtin:keys'))
        self.assertFalse(self.invalid(text=' \n\t ', image='a' * 32))
        self.assertFalse(self.invalid(text='x', image=''))
        # A caption alone is nothing to show either.
        self.assertTrue(self.invalid(text='', image='', caption='c'))


class ReferenceExtractionTests(unittest.TestCase):
    def test_only_step_images_count_wherever_they_nest(self):
        image_id = 'ab' * 16
        found = image_references({'clients': [{'systems': [{'blocks': [
            {'kind': 'step', 'image': image_id},
            {'title': 'code', 'content': 'cat ' + image_id},  # hex in code is not a reference
            {'kind': 'step', 'image': 'builtin:keys'},  # builtin slugs are not uploads
            {'kind': 'step', 'image': 'G' * 32},  # malformed ids never were uploads
        ]}]}]})
        self.assertEqual(found, {image_id})
        self.assertEqual(image_references('plain notes'), set())
        self.assertEqual(image_references(None), set())
        self.assertEqual(image_references({'kind': 'step'}), set())  # missing image key
        self.assertEqual(image_references([{'kind': 'step', 'image': image_id}]), {image_id})

    def test_step_detection_reads_the_raw_shape(self):
        self.assertTrue(document_has_steps({'a': [{'kind': 'step'}]}))
        self.assertTrue(document_has_steps({'clients': {'anything': {'kind': 'step'}}}))
        self.assertFalse(document_has_steps({'a': [{'kind': 'stepx'}]}))
        self.assertFalse(document_has_steps({'a': [{'title': 't'}]}))
        self.assertFalse(document_has_steps('plain notes'))
        self.assertFalse(document_has_steps(None))
        # A step-looking string inside code is data, not a step object.
        self.assertFalse(document_has_steps({'blocks': [{'content': '{"kind": "step"}'}]}))


class UploadTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(':memory:')
        self.addCleanup(self.store.close)
        self.images = GuideImages(self.store)

    def upload(self, body=None, scope='scope-a'):
        return asyncio.run(self.images.upload(Body(encode() if body is None else body), scope))

    def rows(self, scope='scope-a'):
        return self.store._db.execute('SELECT * FROM guide_images WHERE scope=?', (scope,)).fetchall()

    def test_pixels_survive_and_metadata_does_not(self):
        original = Image.new('RGB', (6, 5), (10, 20, 30))
        buffer = io.BytesIO()
        original.save(buffer, format='PNG', pnginfo=None)
        result = self.upload(buffer.getvalue())
        probe = decode(self.images.read('scope-a', result['id'])['src'])
        self.assertEqual((probe.format, probe.size), ('PNG', (6, 5)))
        self.assertEqual(list(probe.convert('RGB').getdata()), list(original.getdata()))
        self.assertEqual(len(result['id']), 32)
        self.assertEqual(self.rows()[0]['state'], 'pending')

    def test_jpeg_orientation_is_baked_in_and_exif_is_stripped(self):
        image = Image.new('RGB', (2, 4), (0, 255, 0))
        exif = Image.Exif()
        exif[274] = 6  # rotated: what was 2x4 displays as 4x2
        exif[271] = 'private camera maker'
        buffer = io.BytesIO()
        image.save(buffer, format='JPEG', exif=exif)
        self.assertIn(b'private camera maker', buffer.getvalue())
        result = self.upload(buffer.getvalue())
        stat = self.images.stat('scope-a', result['id'])
        self.assertEqual((stat['width'], stat['height']), (4, 2))
        probe = decode(self.images.read('scope-a', result['id'])['src'])
        self.assertEqual(probe.format, 'JPEG')
        self.assertNotIn(b'private camera maker', base64.b64decode(
            self.images.read('scope-a', result['id'])['src'].split('base64,')[1]))

    def test_encoder_drops_implicit_colour_profiles_and_comments(self):
        for fmt in ('PNG', 'JPEG', 'WEBP'):
            with self.subTest(fmt=fmt):
                body = encode(fmt, icc_profile=b'private_fixture_profile', comment=b'private_fixture_comment')
                image_id = self.upload(body)['id']
                probe = decode(self.images.read('scope-a', image_id)['src'])
                self.assertNotIn('icc_profile', probe.info)
                self.assertNotIn('comment', probe.info)

    def test_palette_cmyk_and_alpha_inputs_are_reencoded_to_browser_modes(self):
        palette = Image.new('P', (3, 3))
        palette.putpalette([255, 0, 0] + [0, 0, 0] * 255)
        for source in (palette, Image.new('RGBA', (3, 3), (1, 2, 3, 4)), Image.new('LA', (3, 3), (7, 200)),
                       Image.new('1', (3, 3), 1)):
            buffer = io.BytesIO()
            source.save(buffer, format='PNG')
            result = self.upload(buffer.getvalue())
            probe = decode(self.images.read('scope-a', result['id'])['src'])
            self.assertIn(probe.mode, ('RGB', 'RGBA'))
        buffer = io.BytesIO()
        Image.new('CMYK', (3, 3), (0, 100, 100, 0)).save(buffer, format='JPEG')
        result = self.upload(buffer.getvalue())
        self.assertEqual(decode(self.images.read('scope-a', result['id'])['src']).mode, 'RGB')

    def test_webp_round_trips_as_webp(self):
        result = self.upload(encode('WEBP'))
        src = self.images.read('scope-a', result['id'])['src']
        self.assertTrue(src.startswith('data:image/webp;base64,'))
        probe = decode(src)
        self.assertEqual(probe.format, 'WEBP')

    def test_refusals_store_nothing(self):
        junk = [b'', b'not an image', b'{"json": true}', b'<svg xmlns="http://www.w3.org/2000/svg"><rect/></svg>',
                encode('GIF'), encode('BMP'), encode('TIFF'), animated('GIF'), animated('WEBP'), animated('PNG'),
                encode(size=(8193, 1)), encode(size=(1, 8193)), b'x' * (MAX_BYTES + 1)]
        statuses = []
        for body in junk:
            try:
                self.upload(body)
                statuses.append(None)
            except Exception as exc:
                statuses.append(getattr(exc, 'status_code', type(exc).__name__))
        self.assertNotIn(None, statuses)
        self.assertEqual(self.rows(), [])
        # Truncated decodes: half of a valid file is not a valid picture.
        half = encode(size=(64, 64))[: len(encode(size=(64, 64))) // 3]
        try:
            self.upload(half)
            self.fail('truncated image accepted')
        except Exception as exc:
            self.assertEqual(getattr(exc, 'status_code', None), 422)
        self.assertEqual(self.rows(), [])

    def test_upload_size_limit_beats_parsing(self):
        try:
            self.upload(encode() + b'x' * MAX_BYTES)
            self.fail('oversized upload accepted')
        except Exception as exc:
            self.assertEqual(getattr(exc, 'status_code', None), 413)
        self.assertEqual(self.rows(), [])

    def test_scopes_never_see_each_other(self):
        one = self.upload(scope='scope-a')['id']
        two = self.upload(scope='scope-b')['id']
        for scope, image_id in (('scope-b', one), ('scope-a', two), ('', one), ('scope-c', one)):
            with self.assertRaises(Exception) as failure:
                self.images.read(scope, image_id)
            self.assertEqual(failure.exception.status_code, 404)
        # An id from one scope can never satisfy another scope's save either.
        with self.assertRaises(Exception) as failure:
            self.images.save('scope-b', {'kind': 'step', 'image': one})
        self.assertEqual(failure.exception.status_code, 409)
        self.assertIsNone(self.store.get_setting('scope-b'))

    def test_quota_counts_and_bytes(self):
        tiny = encode(size=(1, 1))
        with patch.object(guide_images, 'MAX_COUNT', 3):
            for _ in range(3):
                self.upload(tiny)
            with self.assertRaises(Exception) as failure:
                self.upload(tiny)
            self.assertEqual(failure.exception.status_code, 422)
        with patch.object(guide_images, 'MAX_TOTAL_BYTES', 1):
            other = GuideImages(Store(':memory:'))
            try:
                with self.assertRaises(Exception) as failure:
                    asyncio.run(other.upload(Body(tiny), 'full'))
                self.assertEqual(failure.exception.status_code, 422)
            finally:
                other._store.close()

    def test_two_instances_share_the_tables(self):
        again = GuideImages(self.store)  # schema creation is idempotent
        result = self.upload()
        self.assertEqual(again.read('scope-a', result['id'])['src'], self.images.read('scope-a', result['id'])['src'])


class SaveLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(':memory:')
        self.addCleanup(self.store.close)
        self.images = GuideImages(self.store)
        self.scope = 'key_guide:abc:3'

    def upload(self):
        return asyncio.run(self.images.upload(Body(encode()), self.scope))['id']

    def exists(self, image_id):
        return self.store._db.execute('SELECT 1 FROM guide_images WHERE id=?', (image_id,)).fetchone() is not None

    def state(self, image_id):
        row = self.store._db.execute('SELECT state FROM guide_images WHERE id=?', (image_id,)).fetchone()
        return row['state'] if row else None

    def doc(self, *image_ids):
        return {'clients': [{'systems': [{'blocks': [
            {'kind': 'step', 'title': 't', 'text': 'x', 'image': image_id, 'caption': ''} for image_id in image_ids]}]}]}

    def test_new_upload_reclaims_abandoned_drafts_before_checking_quota(self):
        used = self.upload()
        self.images.save(self.scope, self.doc(used))
        abandoned = self.upload()
        with self.store._db:
            self.store._db.execute('UPDATE guide_images SET created=?', (time.time() - PENDING_TTL_SECONDS - 1,))
        with patch.object(guide_images, 'MAX_COUNT', 2):
            fresh = self.upload()
        self.assertFalse(self.exists(abandoned))
        self.assertEqual(self.state(used), 'committed')
        self.assertEqual(self.state(fresh), 'pending')

    def test_save_commits_only_the_references_that_resolve(self):
        image_id = self.upload()
        self.images.save(self.scope, self.doc(image_id))
        self.assertEqual(self.state(image_id), 'committed')
        self.assertEqual(self.store.get_setting(self.scope), self.doc(image_id))

    def test_missing_references_refuse_the_whole_save(self):
        image_id = self.upload()
        self.images.save(self.scope, self.doc(image_id))
        before = self.store.get_setting(self.scope)
        self.store._db.execute('DELETE FROM guide_images WHERE id=?', (image_id,))
        self.store._db.commit()
        with self.assertRaises(Exception) as failure:
            self.images.save(self.scope, self.doc(image_id))
        self.assertEqual(failure.exception.status_code, 409)
        self.assertEqual(self.store.get_setting(self.scope), before)  # the previous document survived
        self.assertIsNone(self.store.get_setting(self.scope + ':other'))

    def test_partial_reference_failure_writes_nothing(self):
        good = self.upload()
        with self.assertRaises(Exception):
            self.images.save(self.scope, self.doc(good, 'f' * 32))
        self.assertIsNone(self.store.get_setting(self.scope))  # no document
        self.assertEqual(self.state(good), 'pending')  # and nothing was committed either

    def test_unreferenced_committed_images_are_removed_on_the_next_save(self):
        keep, drop = self.upload(), self.upload()
        self.images.save(self.scope, self.doc(keep, drop))
        self.assertTrue(self.exists(drop))
        self.images.save(self.scope, self.doc(keep))
        self.assertFalse(self.exists(drop))
        self.assertTrue(self.exists(keep))
        self.images.save(self.scope, 'plain notes, no document structure')
        self.assertFalse(self.exists(keep))

    def test_clearing_the_document_removes_its_images_but_keeps_fresh_uploads(self):
        used, fresh = self.upload(), self.upload()
        self.images.save(self.scope, self.doc(used))
        self.images.save(self.scope, None)
        self.assertIsNone(self.store.get_setting(self.scope))
        self.assertFalse(self.exists(used))
        self.assertTrue(self.exists(fresh))  # a pending upload nobody saved yet survives

    def test_abandoned_uploads_expire_and_fresh_ones_survive(self):
        old, fresh = self.upload(), self.upload()
        self.store._db.execute('UPDATE guide_images SET created=? WHERE id=?',
                               (time.time() - PENDING_TTL_SECONDS - 10, old))
        self.store._db.commit()
        self.images.save(self.scope, self.doc(fresh))
        self.assertFalse(self.exists(old))
        self.assertTrue(self.exists(fresh))

    def test_an_expired_upload_can_still_be_committed_by_the_save_that_references_it(self):
        image_id = self.upload()
        self.store._db.execute('UPDATE guide_images SET created=? WHERE id=?',
                               (time.time() - PENDING_TTL_SECONDS - 10, image_id))
        self.store._db.commit()
        self.images.save(self.scope, self.doc(image_id))  # the reference wins over the expiry
        self.assertEqual(self.state(image_id), 'committed')
        self.assertTrue(self.exists(image_id))

    def test_string_documents_and_clearing_keep_no_references(self):
        self.images.save(self.scope, 'plain notes')
        self.assertEqual(self.store.get_setting(self.scope), 'plain notes')
        self.images.save(self.scope, None)
        self.assertIsNone(self.store.get_setting(self.scope))

    def test_reads_after_removal_are_not_found(self):
        image_id = self.upload()
        self.images.save(self.scope, self.doc(image_id))
        self.images.save(self.scope, self.doc())  # drops the step
        for reader in (lambda: self.images.read(self.scope, image_id),):
            with self.assertRaises(Exception) as failure:
                reader()
            self.assertEqual(failure.exception.status_code, 404)

    def test_audits_never_carry_image_bytes(self):
        image_id = self.upload()
        data = self.store._db.execute('SELECT data FROM guide_images WHERE id=?', (image_id,)).fetchone()['data']
        self.assertGreater(len(data), 0)
        stat = self.images.stat(self.scope, image_id)
        self.assertEqual(set(stat), {'width', 'height', 'bytes'})
        self.assertIsNone(self.images.stat(self.scope, '0' * 32))


if __name__ == '__main__':
    unittest.main()
