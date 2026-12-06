"""Magic Pass 시연용 굿즈와 실험의 취향 분포."""

REWARDS = (
    ("bag", "캔버스 가방", "나들이·수납"),
    ("figure", "마스코트 피규어", "전시·수집"),
    ("wallet", "카드 지갑", "휴대·실용"),
    ("bracelet", "별빛 팔찌", "장신구"),
    ("cap", "자수 모자", "야외·패션"),
    ("bookmark", "별빛 책갈피", "독서·문구"),
    ("notebook", "하드커버 공책", "기록·문구"),
    ("bank", "도자기 저금통", "가족·기념"),
    ("scarf", "니트 목도리", "계절·패션"),
    ("shirt", "마스코트 티셔츠", "의류·기념"),
)
REWARD_IDS = frozenset(row[0] for row in REWARDS)
CATALOG = tuple({"id": key, "name": name, "category": category, "image": f"/rewards/{key}.webp"}
                for key, name, category in REWARDS)

PERSONAS = (
    ("가족 나들이", ("bank", "bag", "cap", "shirt")),
    ("캐릭터 수집", ("figure", "bank", "bookmark", "bracelet")),
    ("패션·액세서리", ("bracelet", "scarf", "cap", "shirt")),
    ("독서·기록", ("bookmark", "notebook", "bag", "figure")),
    ("일상 실용", ("wallet", "bag", "notebook", "cap")),
)
