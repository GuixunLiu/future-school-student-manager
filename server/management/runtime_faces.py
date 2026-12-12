"""Encrypted SFace profiles and server-side identity verification.

Original camera frames stay in the browser. A web check-in can also supply a
small aligned portrait, encrypted separately from the recognition descriptors.
"""
import base64
import json
import math
import struct
import zlib

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.exceptions import InvalidTag

from business.store import Problem


FACE_MODEL = 'sface-int8bq-v1'
FRAME_COUNT = 3
DESCRIPTOR_SIZE = 128
AVATAR_SIZE = 64
AVATAR_BASE64_LIMIT = 24000
PNG_SIGNATURE = b'\x89PNG\r\n\x1a\n'


def checked_avatar(value):
    """Keep only image data from a bounded, non-interlaced RGB(A) thumbnail."""
    if not value or len(value) > AVATAR_BASE64_LIMIT:
        return None
    try:
        raw = base64.b64decode(value, validate=True)
        if not raw.startswith(PNG_SIGNATURE):
            return None
        src = memoryview(raw)
        offset = len(PNG_SIGNATURE)
        header = None
        compressed = bytearray()
        while offset + 12 <= len(src):
            length, kind = struct.unpack_from('>I4s', src, offset)
            end = offset + 12 + length
            if end > len(src):
                return None
            data = src[offset + 8:end - 4]
            if zlib.crc32(src[offset + 4:end - 4]) != struct.unpack_from('>I', src, end - 4)[0]:
                return None
            if header is None:
                if kind != b'IHDR' or length != 13:
                    return None
                width, height, depth, color, compression, filtering, interlace = struct.unpack('>2I5B', data)
                if (width, height, depth) != (AVATAR_SIZE, AVATAR_SIZE, 8) or color not in {2, 6} or any((compression, filtering, interlace)):
                    return None
                header = bytes(data)
                stride = 1 + width * (3 if color == 2 else 4)
            elif kind == b'IDAT':
                compressed.extend(data)
            elif kind == b'IEND':
                if length or end != len(src):
                    return None
                expected_size = height * stride
                decoder = zlib.decompressobj()
                pixels = decoder.decompress(compressed, expected_size + 1)
                if (len(pixels) != expected_size or not decoder.eof or decoder.unused_data
                        or any(code > 4 for code in pixels[::stride])):
                    return None
                return PNG_SIGNATURE + _png_chunk(b'IHDR', header) + _png_chunk(b'IDAT', zlib.compress(pixels)) + _png_chunk(b'IEND', b'')
            elif not kind[0] & 32:
                return None
            offset = end
    except (TypeError, ValueError, zlib.error):
        return None
    return None


def _png_chunk(kind, data):
    return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))


def validate_frames(frames):
    if not isinstance(frames, list) or len(frames) != FRAME_COUNT:
        raise Problem(422, 'invalid_face_frames', '需要连续采集 3 帧人脸特征')
    normalized = []
    for frame in frames:
        if not isinstance(frame, list) or len(frame) != DESCRIPTOR_SIZE:
            raise Problem(422, 'invalid_face_descriptor', '人脸特征必须为 128 维')
        if any(isinstance(value, bool) or not isinstance(value, (int, float))
               or not math.isfinite(value) for value in frame):
            raise Problem(422, 'invalid_face_descriptor', '人脸特征包含无效数值')
        norm = math.sqrt(math.fsum(float(value) ** 2 for value in frame))
        if not 0.95 <= norm <= 1.05:
            raise Problem(422, 'invalid_face_descriptor', '人脸特征未正确归一化')
        normalized.append([float(value) / norm for value in frame])
    for index in range(1, FRAME_COUNT):
        if cosine(normalized[0], normalized[index]) < 0.25:
            raise Problem(409, 'face_frames_inconsistent', '连续画面不是同一张稳定人脸，请重新采集')
    return normalized


def cosine(left, right):
    return math.fsum(a * b for a, b in zip(left, right))


class FaceCipher:
    def __init__(self, encoded_key):
        try:
            key = base64.urlsafe_b64decode(encoded_key.encode('ascii'))
            if len(key) != 32:
                raise ValueError('wrong key length')
            self.cipher = AESGCM(key)
        except (AttributeError, UnicodeError, ValueError):
            raise Problem(503, 'face_not_configured', '服务器尚未配置人脸档案加密密钥') from None

    @staticmethod
    def associated_data(org_id, student_id):
        return '\0'.join((org_id, student_id, FACE_MODEL)).encode('utf-8')

    def encrypt(self, org_id, student_id, frames, nonce):
        if len(nonce) != 12:
            raise ValueError('AES-GCM nonce must contain 12 bytes')
        plaintext = json.dumps(frames, ensure_ascii=True, separators=(',', ':')).encode('ascii')
        return nonce + self.cipher.encrypt(nonce, plaintext, self.associated_data(org_id, student_id))

    def decrypt(self, org_id, student_id, stored):
        raw = bytes(stored)
        if len(raw) < 29:
            raise Problem(409, 'face_profile_invalid', '人脸档案无法读取，请重新录入')
        try:
            frames = json.loads(self.cipher.decrypt(raw[:12], raw[12:], self.associated_data(org_id, student_id)))
        except (InvalidTag, ValueError, TypeError):
            raise Problem(409, 'face_profile_invalid', '人脸档案无法读取，请由校区管理员重新录入') from None
        return validate_frames(frames)

    @staticmethod
    def avatar_context(org_id, student_id, profile_id):
        return '\0'.join(('avatar-png-v1', org_id, student_id, profile_id)).encode('utf-8')

    def encrypt_avatar(self, org_id, student_id, profile_id, portrait, nonce):
        context = self.avatar_context(org_id, student_id, profile_id)
        return nonce + self.cipher.encrypt(nonce, portrait, context)

    def decrypt_avatar(self, org_id, student_id, profile_id, stored):
        raw = bytes(stored)
        context = self.avatar_context(org_id, student_id, profile_id)
        try:
            return self.cipher.decrypt(raw[:12], raw[12:], context)
        except (InvalidTag, ValueError):
            raise Problem(404, 'student_avatar_missing', '暂无学生头像') from None


def verify_face(query_frames, profile_frames):
    """Compare the camera samples with one selected student's profile."""
    frame_scores = [max(cosine(query, saved) for saved in profile_frames) for query in query_frames]
    score = math.fsum(frame_scores) / FRAME_COUNT
    if score < 0.52 or min(frame_scores) < 0.48:
        raise Problem(409, 'face_not_recognized', '与所选学生的人脸不匹配，请确认是这位学生本人后重试')
    return round(score, 6)
