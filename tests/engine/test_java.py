"""The Java frontend (experimental): Spring Boot routes and their auth, read by `java/` (a JVM process) and walked by
the shared engine. Skipped where there is no Java 17+ or no built jar (`mvn -f java/pom.xml package`)."""
import os

import pytest

from lenscheck.engine import analyze_repo, java
from lenscheck.review.diff import is_open

FIXTURE = os.path.join(os.path.dirname(os.path.dirname(__file__)), "fixtures", "spring-mini")
needs_java = pytest.mark.skipif(not (java._java() and java._jar()), reason="needs Java 17+ and lenscheck-java.jar")


@needs_java
def test_spring_routes_and_who_may_call_them(monkeypatch):
    monkeypatch.setenv("LENSCHECK_EXPERIMENTAL", "java")
    eps = {(",".join(e.methods), e.route): e for e in analyze_repo(FIXTURE)}
    assert set(eps) == {("POST", "/api/register"), ("GET", "/api/account"), ("DELETE", "/api/admin/users/{login}")}
    register = eps[("POST", "/api/register")]
    assert is_open(register) and "permitAll()" in register.e2_auth.items[0], register.e2_auth     # the chain opens it
    assert not is_open(eps[("GET", "/api/account")])                                                 # /api/** login
    admin = eps[("DELETE", "/api/admin/users/{login}")]
    assert not is_open(admin) and any("PreAuthorize" in i for i in admin.e2_auth.items)
    assert register.handler == "AccountResource.register" and register.file.endswith("AccountResource.java")


def test_no_java_endpoints_without_the_experimental_flag(monkeypatch):
    monkeypatch.delenv("LENSCHECK_EXPERIMENTAL", raising=False)
    assert analyze_repo(FIXTURE) == []
