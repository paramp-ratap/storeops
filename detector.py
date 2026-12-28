"""Two-stage object detector for synthetic pizza inspection images."""

import argparse
import io
import json
import math
import random
from pathlib import Path

import numpy as np
import torch
from PIL import Image, ImageDraw, ImageFilter, ImageOps
from torch import nn
from torch.nn import functional as F


SIZE = 96
CELL = 8
GRID = SIZE // CELL
LABELS = ("Pepperoni", "Mushroom")
ROOT = Path(__file__).resolve().parent
MODEL_FILE = ROOT / "model.pt"
SAMPLE_FILE = ROOT / "static" / "inspection-sample.png"


class ToppingDetector(nn.Module):
    def __init__(self):
        super().__init__()
        self.features = nn.Sequential(
            nn.Conv2d(3, 16, 5, stride=2, padding=2), nn.ReLU(),
            nn.Conv2d(16, 24, 3, stride=2, padding=1), nn.ReLU(),
            nn.Conv2d(24, 32, 3, stride=2, padding=1), nn.ReLU(),
            nn.Conv2d(32, 32, 3, padding=1), nn.ReLU(),
            nn.Conv2d(32, 7, 1),
        )

    def forward(self, images):
        return self.features(images)


def scene(seed, *, target_domain):
    rng = random.Random(seed)
    image = Image.new("RGB", (SIZE, SIZE), (36, 43, 41) if target_domain else (65, 73, 81))
    draw = ImageDraw.Draw(image)
    cx, cy = rng.randint(45, 51), rng.randint(45, 51)
    radius = rng.randint(41, 44)

    def ellipse(x, y, rx, ry, color):
        draw.ellipse((x - rx, y - ry, x + rx, y + ry), fill=color)

    ellipse(cx + 1, cy + 2, radius + 1, radius + 1, (24, 25, 23))
    ellipse(cx, cy, radius, radius, (159, 86, 36))
    ellipse(cx, cy - 1, radius - 2, radius - 2, (210, 138, 70))
    ellipse(cx, cy, radius - 5, radius - 5, (175, 66, 36))
    ellipse(cx, cy, radius - 7, radius - 7, (232, 174, 90))
    if target_domain:
        for _ in range(255):
            x, y = rng.randint(7, 88), rng.randint(7, 88)
            if math.hypot(x - cx, y - cy) < radius - 7:
                ellipse(x, y, rng.randint(0, 2), 1,
                        rng.choice([(211, 142, 72), (242, 189, 111), (192, 117, 60),
                                    (240, 182, 92), (203, 129, 62)]))

    boxes = []
    centers = []
    for _ in range(rng.randint(8, 16)):
        for _ in range(80):
            x, y = rng.randint(16, 79), rng.randint(16, 79)
            if math.hypot(x - cx, y - cy) < radius - 13 and all(
                math.hypot(x - px, y - py) >= 12 for px, py in centers
            ):
                break
        else:
            continue
        centers.append((x, y))
        topping = rng.randrange(3 if target_domain else 2)
        r = rng.randint(4, 6)
        if topping == 0:
            ellipse(x, y + 1, r, r, (121, 52, 38))
            ellipse(x, y, r, r, (rng.randint(155, 197), rng.randint(44, 66), 39))
            for _ in range(4):
                ellipse(x + rng.randint(-2, 2), y + rng.randint(-2, 2), 0, 0, (239, 128, 79))
            boxes.append((topping, x - r, y - r, x + r, y + r))
        elif topping == 1:
            draw.rounded_rectangle((x - 2, y - 1, x + 2, y + 4), radius=1, fill=(219, 196, 152))
            draw.pieslice((x - r, y - r, x + r, y + r), 180, 360,
                          fill=(244, rng.randint(215, 233), 179), outline=(125, 95, 65))
            boxes.append((topping, x - r, y - r, x + r, y + 4))
        else:
            ellipse(x, y, 3, 2, rng.choice([(56, 45, 34), (76, 92, 46), (139, 83, 34)]))
            ellipse(x, y, 1, 1, (221, 163, 85))
    if target_domain:
        pixels = np.asarray(image, dtype=np.float32)
        generator = np.random.default_rng(seed)
        pixels = pixels * generator.uniform(.83, 1.12, (1, 1, 3))
        pixels += generator.normal(0, 3, (SIZE, SIZE, 1))
        image = Image.fromarray(np.clip(pixels, 0, 255).astype(np.uint8)).filter(
            ImageFilter.GaussianBlur(rng.uniform(0, .48))
        )
    return image, boxes


def image_tensor(image):
    resized = image.convert("RGB").resize((SIZE, SIZE), Image.Resampling.BILINEAR)
    return torch.from_numpy(np.array(resized, dtype=np.float32) / 255).permute(2, 0, 1)


def examples(count, seed, target_domain):
    images, labels, offsets = [], [], []
    for index in range(count):
        image, boxes = scene(seed + index, target_domain=target_domain)
        classes = torch.zeros((GRID, GRID), dtype=torch.long)
        bounds = torch.zeros((4, GRID, GRID))
        for label, x0, y0, x1, y1 in boxes:
            x, y = (x0 + x1) / 2, (y0 + y1) / 2
            column, row = int(x // CELL), int(y // CELL)
            classes[row, column] = label + 1
            bounds[:, row, column] = torch.tensor(
                [x / CELL - column, y / CELL - row, (x1 - x0) / CELL, (y1 - y0) / CELL]
            )
        images.append(image_tensor(image))
        labels.append(classes)
        offsets.append(bounds)
    return torch.stack(images), torch.stack(labels), torch.stack(offsets)


def train_stage(model, *, count, seed, target_domain, epochs, rate):
    images, labels, offsets = examples(count, seed, target_domain)
    optimizer = torch.optim.AdamW(model.parameters(), lr=rate)
    weights = torch.tensor([1.0, 8.0, 8.0])
    model.train()
    for epoch in range(epochs):
        for batch in torch.randperm(count).split(32):
            scores = model(images[batch])
            classes = labels[batch]
            positive = classes > 0
            positions = scores[:, 3:].permute(0, 2, 3, 1)[positive]
            targets = offsets[batch].permute(0, 2, 3, 1)[positive]
            loss = F.cross_entropy(scores[:, :3], classes, weight=weights)
            loss = loss + 2 * F.smooth_l1_loss(positions, targets)
            optimizer.zero_grad()
            loss.backward()
            optimizer.step()
        print(f"{'fine-tune' if target_domain else 'pretrain'} {epoch + 1}/{epochs}: {loss.item():.3f}",
              flush=True)


def overlap(first, second):
    x0, y0 = max(first[0], second[0]), max(first[1], second[1])
    x1, y1 = min(first[2], second[2]), min(first[3], second[3])
    intersection = max(0, x1 - x0) * max(0, y1 - y0)
    first_area = (first[2] - first[0]) * (first[3] - first[1])
    second_area = (second[2] - second[0]) * (second[3] - second[1])
    return intersection / max(1e-9, first_area + second_area - intersection)


@torch.inference_mode()
def predict(model, image, threshold=0.56):
    scores = model(image_tensor(image).unsqueeze(0))[0]
    probabilities = scores[:3].softmax(dim=0)
    candidates = []
    for row, col in torch.nonzero(probabilities[1:].amax(dim=0) >= threshold).tolist():
        certainty, label = probabilities[1:, row, col].max(dim=0)
        dx, dy, width, height = scores[3:, row, col].tolist()
        x = (col + min(1, max(0, dx))) / GRID
        y = (row + min(1, max(0, dy))) / GRID
        half_w = max(.4, min(2, width)) / (2 * GRID)
        half_h = max(.4, min(2, height)) / (2 * GRID)
        bounds = [max(0, x - half_w), max(0, y - half_h), min(1, x + half_w), min(1, y + half_h)]
        candidates.append({"label": LABELS[label.item()], "confidence": round(certainty.item(), 3),
                           "box": [round(coordinate, 5) for coordinate in bounds]})
    detections = []
    for candidate in sorted(candidates, key=lambda item: item["confidence"], reverse=True):
        if all(overlap(candidate["box"], item["box"]) < .27 for item in detections):
            detections.append(candidate)
    return detections


def evaluate(model):
    model.eval()
    true_positive = predictions = targets = 0
    for index in range(60):
        image, annotations = scene(40_000 + index, target_domain=True)
        unmatched = [(LABELS[label], [point / SIZE for point in box]) for label, *box in annotations]
        output = predict(model, image)
        targets += len(unmatched)
        predictions += len(output)
        for detected in output:
            for index, (label, box) in enumerate(unmatched):
                if detected["label"] == label and overlap(detected["box"], box) >= .5:
                    true_positive += 1
                    unmatched.pop(index)
                    break
    return {"images": 60, "iou": .5, "threshold": .56,
            "precision": round(true_positive / max(1, predictions), 3),
            "recall": round(true_positive / targets, 3)}


def load_model():
    torch.set_num_threads(1)
    model = ToppingDetector()
    model.load_state_dict(torch.load(MODEL_FILE, weights_only=True, map_location="cpu"))
    return model.eval()


def open_image(raw):
    try:
        with Image.open(io.BytesIO(raw)) as image:
            if image.format not in {"JPEG", "PNG", "WEBP"}:
                raise ValueError("Upload a JPEG, PNG or WebP image.")
            if image.width * image.height > 12_000_000 or min(image.size) < 32:
                raise ValueError("Use an image at least 32 × 32 pixels and at most 12 megapixels.")
            return ImageOps.exif_transpose(image).convert("RGB")
    except (OSError, Image.DecompressionBombError) as exc:
        raise ValueError("The image could not be decoded.") from exc


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--epochs", type=int, default=10, help="Number of epochs in each stage.")
    config = parser.parse_args()
    if config.epochs < 1:
        parser.error("--epochs must be positive")
    torch.manual_seed(241)
    torch.set_num_threads(2)
    model = ToppingDetector()
    train_stage(model, count=640, seed=1_000, target_domain=False,
                epochs=config.epochs, rate=.002)
    baseline = evaluate(model)
    train_stage(model, count=640, seed=20_000, target_domain=True,
                epochs=config.epochs, rate=.001)
    results = {"before_fine_tuning": baseline, "after_fine_tuning": evaluate(model)}
    torch.save(model.state_dict(), MODEL_FILE)
    sample, _ = scene(80_045, target_domain=True)
    sample.resize((384, 384), Image.Resampling.LANCZOS).save(SAMPLE_FILE)
    (ROOT / "model-metrics.json").write_text(json.dumps(results, indent=2) + "\n")
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
