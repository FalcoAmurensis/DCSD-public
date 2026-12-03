"""Program and tray icon shared by the desktop shell and Windows packager."""
from PIL import Image, ImageDraw, ImageFont


def icon_image(size=64, alert=False):
    image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle([1, 1, size - 2, size - 2], radius=int(size * .24),
                           fill=(19, 43, 40, 255), outline=(91, 224, 180, 255), width=max(1, size // 22))
    try:
        font = ImageFont.truetype("segoeuib.ttf", int(size * .62))
    except OSError:
        font = ImageFont.load_default()
    draw.text((size / 2, size / 2 + size * .02), "D", fill=(91, 224, 180, 255), font=font, anchor="mm")
    if alert:
        radius = size * .2
        draw.ellipse([size - 2 * radius - 1, 1, size - 1, 2 * radius + 1], fill=(255, 110, 115, 255),
                     outline=(11, 16, 23, 255), width=max(1, size // 32))
    return image
