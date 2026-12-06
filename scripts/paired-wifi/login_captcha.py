"""Generate a small raster CAPTCHA without exposing characters in image metadata."""
import secrets


ALPHABET = 'ABCDEFGHJKLMNPRSTUVWXYZ'
WIDTH, HEIGHT = 184, 66


def generate():
    import cv2
    import numpy as np

    random = secrets.SystemRandom()
    answer = ''.join(random.choice(ALPHABET) for _ in range(4))
    canvas = np.full((HEIGHT, WIDTH), 245, dtype=np.uint8)
    fonts = (cv2.FONT_HERSHEY_DUPLEX, cv2.FONT_HERSHEY_COMPLEX, cv2.FONT_HERSHEY_TRIPLEX)
    for index, char in enumerate(answer):
        font = random.choice(fonts)
        scale, stroke = random.uniform(1.13, 1.37), random.choice((2, 2, 3))
        (width, height), _ = cv2.getTextSize(char, font, scale, stroke)
        x = 27 + 41 * index + random.randint(-5, 5)
        y = 33 + random.randint(-6, 6)
        glyph = np.full_like(canvas, 255)
        cv2.putText(glyph, char, (x - width // 2, y + height // 2), font, scale,
                    random.randint(28, 63), stroke, cv2.LINE_AA)
        transform = cv2.getRotationMatrix2D((x, y), random.uniform(-19, 19), 1)
        rotated = cv2.warpAffine(glyph, transform, (WIDTH, HEIGHT), borderValue=255)
        np.minimum(canvas, rotated, out=canvas)
    for _ in range(8):
        start, end = [(random.randrange(WIDTH), random.randrange(HEIGHT)) for _ in range(2)]
        cv2.line(canvas, start, end, random.randint(133, 205), 1, cv2.LINE_AA)
    for _ in range(80):
        center = random.randrange(WIDTH), random.randrange(HEIGHT)
        cv2.circle(canvas, center, random.choice((0, 1, 1)), random.randint(117, 224), -1, cv2.LINE_AA)
    ok, png = cv2.imencode('.png', canvas, [cv2.IMWRITE_PNG_COMPRESSION, 5])
    if not ok:
        raise RuntimeError('Could not generate a login challenge image')
    return answer, png.tobytes()
