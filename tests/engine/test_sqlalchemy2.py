"""SQLAlchemy 2 / Flask-SQLAlchemy 3: a statement (`sa.select(User).where(...)`, `sa.update(Post)`) is a read or a
write once it runs, inline, chained or kept in a variable; `session.get(Model, pk)` reads; `session.add(Post())`
names the model it builds. Django's `request.session.get(KEY)` is not a model."""
from lenscheck.engine import analyze_repo


def _write(root, rel, src):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(src)


def test_sqlalchemy_2_statements_read_and_write_their_models(tmp_path):
    r = tmp_path / "svc"
    _write(r, "app/__init__.py", "from flask_sqlalchemy import SQLAlchemy\ndb = SQLAlchemy()\n")
    _write(r, "app/models.py",
           "import sqlalchemy as sa\nimport sqlalchemy.orm as so\nfrom app import db\n"
           "class User(db.Model):\n    id: so.Mapped[int] = so.mapped_column(primary_key=True)\n"
           "class Post(db.Model):\n    __tablename__ = 'posts'\n    id: so.Mapped[int] = so.mapped_column(primary_key=True)\n")
    _write(r, "app/routes.py",
           "import sqlalchemy as sa\nfrom sqlalchemy import select\nfrom flask import Blueprint, session as flask_session\n"
           "from app import db\nfrom app.models import User, Post\nbp = Blueprint('main', __name__)\nCART_KEY = 'cart'\n"
           "@bp.route('/user/<name>')\ndef user(name):\n    return db.first_or_404(sa.select(User).where(User.id == 1))\n"
           "@bp.route('/posts')\ndef posts():\n    return list(db.session.scalars(sa.select(Post)))\n"
           "@bp.route('/get/<int:pk>')\ndef get(pk):\n    return db.session.get(User, pk)\n"
           "@bp.route('/count')\ndef count():\n    return db.session.scalar(sa.select(sa.func.count()).select_from(Post))\n"
           "@bp.route('/page')\ndef page():\n    q = sa.select(Post).order_by(Post.id)\n    return db.paginate(q.where(Post.id > 1))\n"
           "@bp.route('/new', methods=['POST'])\ndef new():\n    db.session.add(Post())\n"
           "@bp.route('/del', methods=['POST'])\ndef dele():\n    db.session.execute(sa.delete(Post).where(Post.id == 1))\n"
           "@bp.route('/upd', methods=['POST'])\ndef upd():\n    db.session.execute(sa.update(User).values(id=2))\n"
           "@bp.route('/core')\ndef core(conn):\n    return conn.execute(select(User)).all()\n"
           "@bp.route('/cart')\ndef cart(request):\n    return request.session.get(CART_KEY)\n")
    eps = {e.route: {x.split(" @ ")[0].replace(" (via call)", "") for x in e.e3_db_tables.items}
           for e in analyze_repo(str(r))}
    assert eps == {"/user/<name>": {"User:read"}, "/posts": {"Post:read"}, "/get/<int:pk>": {"User:read"},
                   "/count": {"Post:read"}, "/page": {"Post:read"}, "/new": {"Post:write"},
                   "/del": {"Post:write"}, "/upd": {"User:write"}, "/core": {"User:read"}, "/cart": set()}, eps
