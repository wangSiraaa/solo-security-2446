"""The concrete exhibition catalogs used by the validation story.

The 称号 ``dengshi-tulu``（《灯市图录》）沿用数期：

- :data:`RELEASE_ISS1` 第壹期·春灯 —— 同名馆册的第一份合法已验收完整版；
- :data:`RELEASE_ISS2` 第贰期·秋灯 —— **同名但合法版本不同**的第二份完整馆册
  （同一称号、同一书名，期次/正文/字节/凭件全部不同）；
- :data:`RELEASE_ISS1_PATCH` 第壹期的**单变正式版** —— 相对第壹期只改正第二章
  一个错字（``人声顶沸`` → ``人声鼎沸``），其余两章字节逐字不变。

人物/馆别沿用本任务的中文模拟语境，但属于展册编录这条新链路。
"""

from __future__ import annotations

from typing import Any

DESIGNATION_ID = "dengshi-tulu"
TITLE = "灯市图录"
PAPER_COMPANION = "《灯市》纸本展册配套电子展册"

CATALOG_SERVICE_ID = "catalog-service"
CATALOGER: dict[str, str] = {"id": "luheng", "name": "陆蘅", "role": "编录经办人"}
ACCEPTOR: dict[str, str] = {"id": "guheng", "name": "顾衡", "role": "馆方验收签收人"}

HALL_MAIN: dict[str, str] = {"id": "hall-main", "name": "综合馆展厅"}
HALL_OLD: dict[str, str] = {"id": "hall-old", "name": "老馆阅览室"}
HALL_AUTHORITY_OLD: dict[str, str] = {
    "id": "hall-old-authority",
    "name": "老馆借阅委员会",
    "role": "馆方阅读许可签发主体",
}
HALL_AUTHORITY_MAIN: dict[str, str] = {
    "id": "hall-main-authority",
    "name": "综合馆借阅委员会",
    "role": "馆方阅读许可签发主体",
}

TERMINAL_OLD: dict[str, str] = {
    "id": "term-hecheng-01",
    "name": "合成教室一号阅览终端（旧机型）",
    "hall_id": HALL_OLD["id"],
}
TERMINAL_CLASS: dict[str, str] = {
    "id": "term-hecheng-02",
    "name": "合成教室二号阅览终端",
    "hall_id": HALL_MAIN["id"],
}

# ---------------------------------------------------------------------------
# 第壹期·春灯（R1）
# ---------------------------------------------------------------------------

ISS1_CHAPTERS: list[dict[str, Any]] = [
    {
        "id": "ch1",
        "ordinal": 1,
        "title": "第一章 灯市初张",
        "text": (
            "正月十五，合成教室外的灯市初张。阿苓提着一盏兔子灯，"
            "顺着青石板路走到桥头。花灯从街头排到街尾，像把整条河都点亮了。"
            "春灯第一夜，风里有糖画和蜡梅的气味。"
        ),
        "audience_halls": ["hall-main", "hall-old"],
    },
    {
        "id": "ch2",
        "ordinal": 2,
        "title": "第二章 桥头听灯",
        "text": (
            "桥头最热闹，灯市如昼，人声顶沸。阿苓在桥头停住脚步，"
            "听见卖灯人说：“今夜的灯，只照归人。”她把兔子灯举高了些，"
            "灯影在水面轻轻晃。"
        ),
        "audience_halls": ["hall-main", "hall-old"],
    },
    {
        "id": "ch3",
        "ordinal": 3,
        "title": "第三章 归人提灯",
        "text": (
            "夜深时，游人渐渐散去，归人提着灯往巷子里走。"
            "阿苓看见一位老人把一盏莲花灯放进河里，灯影落在水面，像另一串灯。"
            "她忽然明白，展册里记下的不只是灯，还有每一个提灯回家的人。"
        ),
        "audience_halls": ["hall-main"],
    },
]

RELEASE_ISS1 = {
    "release_id": "dengshi-tulu-iss1-accepted",
    "issue_id": "issue-1",
    "issue_name": "第壹期·春灯",
    "edition": "第壹期已验收正式底本",
    "chapters": ISS1_CHAPTERS,
}

# ---------------------------------------------------------------------------
# 第贰期·秋灯（R2）：同名、同称号，不同期、不同正文
# ---------------------------------------------------------------------------

ISS2_CHAPTERS: list[dict[str, Any]] = [
    {
        "id": "ch1",
        "ordinal": 1,
        "title": "第一章 秋灯开坊",
        "text": (
            "八月的灯市换了秋装。桂花开时，灯匠们在合成教室的工坊里扎秋灯，"
            "竹骨绷上素绢，再画一枝金粟。今年的主题是“星河”，"
            "每一盏灯都照着一段旧事。"
        ),
        "audience_halls": ["hall-main", "hall-old"],
    },
    {
        "id": "ch2",
        "ordinal": 2,
        "title": "第二章 灯匠手札",
        "text": (
            "老灯匠说，扎灯先要扎心：骨架正了，灯才立得住。"
            "他教学生把竹篾烤弯、扎牢，再糊上纸。一盏桂花灯要经过十二道手，"
            "差一道，光就不稳。"
        ),
        "audience_halls": ["hall-main", "hall-old"],
    },
    {
        "id": "ch3",
        "ordinal": 3,
        "title": "第三章 月下灯河",
        "text": (
            "中秋夜，秋灯沿河放出，水面浮起一条金色的河。"
            "阅览终端的纸本配套展册翻到这一页时，窗外正好有灯船经过。"
            "孩子们数着灯，把愿望轻声说给河水听。"
        ),
        "audience_halls": ["hall-main"],
    },
]

RELEASE_ISS2 = {
    "release_id": "dengshi-tulu-iss2-accepted",
    "issue_id": "issue-2",
    "issue_name": "第贰期·秋灯",
    "edition": "第贰期已验收正式底本（与第壹期同名不同版）",
    "chapters": ISS2_CHAPTERS,
}

# ---------------------------------------------------------------------------
# 第壹期单变正式版（R1.1）：只改 ch2 一个错字，ch1/ch3 字节不变
# ---------------------------------------------------------------------------

ISS1_PATCH_CHAPTERS: list[dict[str, Any]] = [
    {**ch} for ch in ISS1_CHAPTERS
]
for _ch in ISS1_PATCH_CHAPTERS:
    if _ch["id"] == "ch2":
        _ch["text"] = _ch["text"].replace("人声顶沸", "人声鼎沸")
        assert "人声鼎沸" in _ch["text"] and "人声顶沸" not in _ch["text"]

RELEASE_ISS1_PATCH = {
    "release_id": "dengshi-tulu-iss1-r11",
    "issue_id": "issue-1",
    "issue_name": "第壹期·春灯（单字订正正式版）",
    "edition": "第壹期单变正式版：仅第二章顶沸→鼎沸",
    "chapters": ISS1_PATCH_CHAPTERS,
    "parent_release_id": RELEASE_ISS1["release_id"],
    "single_change": {
        "chapter_id": "ch2",
        "old": "人声顶沸",
        "new": "人声鼎沸",
    },
}

ALL_RELEASES = [RELEASE_ISS1, RELEASE_ISS2, RELEASE_ISS1_PATCH]


def catalog_identity(release: dict[str, Any]) -> dict[str, str]:
    return {
        "designation_id": DESIGNATION_ID,
        "title": TITLE,
        "issue_id": release["issue_id"],
        "issue_name": release["issue_name"],
        "release_id": release["release_id"],
    }
