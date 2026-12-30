"""Run the intake worker with the isolated campus browser fixture."""

import os
import runpy
from unittest.mock import patch

from fastapi.responses import Response
from sqlalchemy import update

fixture = runpy.run_path("tests/assessment_browser_server.py")

from app.db import User
from app.main import create_app
from app.seed import seed
from app.seed_scenarios import docx_bytes
from app.worker import run_intake


def setup(url, root):
    os.environ["FILE_ROOT"] = str(root)
    app = create_app(url, root)
    resume = docx_bytes("个人简历", {"姓名": "演示学生一", "技能": "Python"})
    progress = docx_bytes(
        "中期报告", {"姓名": "演示学生一", "学号": "student2", "已完成工作": "完成实验"}
    )

    @app.get("/sample/{kind}")
    def sample(kind: str):
        return Response(resume if kind == "resume" else progress)

    app.router.routes.insert(0, app.router.routes.pop())
    return app


def namesakes(factory):
    credentials = seed(factory)
    with factory.begin() as session:
        session.execute(
            update(User).where(User.username == "student2").values(name="演示学生一")
        )
    return credentials


with (
    patch("app.main.create_app", setup),
    patch("app.seed.seed", namesakes),
    patch(
        "app.worker.drain",
        run_intake,
    ),
):
    fixture["main"]()
