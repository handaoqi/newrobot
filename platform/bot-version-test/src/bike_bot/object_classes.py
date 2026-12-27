VEHICLE_CLASSES = frozenset({"bicycle", "motorcycle", "car", "truck"})
ANIMAL_CLASSES = frozenset({"bird", "cat", "dog", "horse", "sheep", "cow", "elephant", "bear", "zebra", "giraffe"})
DETECTION_CLASSES = VEHICLE_CLASSES | ANIMAL_CLASSES | {"person"}


def object_category(label: str) -> str:
    return "animal" if label in ANIMAL_CLASSES else label
