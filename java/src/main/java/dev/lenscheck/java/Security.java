package dev.lenscheck.java;

import com.github.javaparser.ast.CompilationUnit;
import com.github.javaparser.ast.Node;
import com.github.javaparser.ast.body.MethodDeclaration;
import com.github.javaparser.ast.expr.Expression;
import com.github.javaparser.ast.expr.FieldAccessExpr;
import com.github.javaparser.ast.expr.MethodCallExpr;
import com.github.javaparser.ast.expr.StringLiteralExpr;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.List;
import java.util.Set;
import java.util.regex.Pattern;

/**
 * Spring Security's {@code SecurityFilterChain}: its ordered request rules ({@code requestMatchers(...)},
 * {@code antMatchers(...)}, {@code anyRequest()}) and what each one requires. The first rule whose pattern matches a
 * route decides. A rule we cannot read stops the search as unknown: we cannot tell whether it matches.
 * shortcut: one chain is read; with several beans (each with its own securityMatcher and order) every route is
 * unknown. Read securityMatcher and @Order when a project needs it.
 */
final class Security {
    private static final Set<String> MATCHERS = Set.of("requestMatchers", "antMatchers", "mvcMatchers", "anyRequest");
    private static final Set<String> OPEN = Set.of("permitAll", "anonymous");
    private static final Set<String> LOGIN = Set.of("authenticated", "fullyAuthenticated", "hasRole", "hasAnyRole",
        "hasAuthority", "hasAnyAuthority", "denyAll", "rememberMe");

    /** One rule: the HTTP verb it is limited to (or null), its path patterns (null: unreadable), what it requires. */
    record Rule(String verb, List<String> patterns, String access, String where) {}

    final List<Rule> rules;
    final int chains;
    final boolean defaultSecurity;      // Spring Security on the classpath and no chain: every request needs a login

    private Security(List<Rule> rules, int chains, boolean defaultSecurity) {
        this.rules = rules;
        this.chains = chains;
        this.defaultSecurity = defaultSecurity;
    }

    static Security read(Index index) {
        List<MethodDeclaration> beans = new ArrayList<>();
        for (CompilationUnit cu : index.units) {
            for (MethodDeclaration m : cu.findAll(MethodDeclaration.class)) {
                boolean chain = m.getType().asString().endsWith("SecurityFilterChain");
                boolean legacy = m.getNameAsString().equals("configure") && m.getParameters().size() == 1
                    && m.getParameter(0).getType().asString().endsWith("HttpSecurity");
                if ((chain || legacy) && m.getBody().isPresent()) beans.add(m);
            }
        }
        List<Rule> rules = new ArrayList<>();
        if (beans.size() == 1) {
            MethodDeclaration bean = beans.get(0);
            List<MethodCallExpr> calls = new ArrayList<>(bean.findAll(MethodCallExpr.class,
                c -> MATCHERS.contains(c.getNameAsString())));
            // source order by the method NAME: a chained call's own range starts where the whole chain starts
            calls.sort(Comparator.comparingInt((MethodCallExpr c) -> Index.line(c.getName()))
                .thenComparingInt(c -> c.getName().getBegin().map(p -> p.column).orElse(0)));
            for (MethodCallExpr c : calls) rules.add(rule(index, c));
        }
        return new Security(rules, beans.size(), beans.isEmpty() && securityOnClasspath(index.root));
    }

    private static Rule rule(Index index, MethodCallExpr call) {
        String where = index.file(call) + ":" + Index.line(call.getName());
        String access = call.getParentNode()
            .filter(p -> p instanceof MethodCallExpr pc && pc.getScope().filter(s -> s == call).isPresent())
            .map(p -> ((MethodCallExpr) p).getNameAsString()).orElse("?");
        if (call.getNameAsString().equals("anyRequest")) return new Rule(null, List.of("/**"), access, where);
        String verb = null;
        List<String> patterns = new ArrayList<>();
        for (Expression arg : call.getArguments()) {
            if (arg instanceof FieldAccessExpr f && f.getScope().toString().endsWith("HttpMethod")) {
                verb = f.getNameAsString();
                continue;
            }
            List<StringLiteralExpr> strings = arg.findAll(StringLiteralExpr.class);
            if (strings.isEmpty()) return new Rule(verb, null, access, where);      // a matcher object we can't read
            strings.forEach(s -> patterns.add(s.asString()));
        }
        return new Rule(verb, patterns.isEmpty() ? List.of("/**") : patterns, access, where);
    }

    private static boolean securityOnClasspath(Path root) {
        for (String build : new String[] {"pom.xml", "build.gradle", "build.gradle.kts"}) {
            try {
                Path p = root.resolve(build);
                if (Files.isRegularFile(p) && Files.readString(p).contains("spring-boot-starter-security")) return true;
            } catch (Exception ignored) {
                // unreadable build file: no default assumed
            }
        }
        return false;
    }

    /** What the chain requires for this route and its verbs (empty: any verb), or null when there is no chain. */
    Auth decide(String route, List<String> verbs) {
        if (chains > 1) return Auth.unknown(null, chains + " SecurityFilterChain beans: which one applies is not read yet — verify");
        if (chains == 0) {
            return defaultSecurity ? Auth.login("Spring Security default (no SecurityFilterChain)",
                "Spring Security is on the classpath with no filter chain: every request needs a login") : null;
        }
        for (Rule r : rules) {
            if (r.patterns == null) return Auth.unknown(r.where, "a requestMatchers rule before this route could not be read — verify");
            if (r.patterns.stream().noneMatch(p -> matches(p, route))) continue;
            boolean allVerbs = r.verb == null || (!verbs.isEmpty() && verbs.stream().allMatch(v -> v.equals(r.verb)));
            boolean someVerbs = allVerbs || verbs.isEmpty() || verbs.contains(r.verb);
            if (!someVerbs) continue;
            String item = "SecurityFilterChain: " + (r.verb == null ? "" : r.verb + " ") + String.join(", ", r.patterns)
                + " " + r.access + "() @ " + r.where;
            if (OPEN.contains(r.access)) return Auth.open(item, "anyone can call it: " + r.access + "() in the security filter chain");
            if (!allVerbs) continue;        // a rule for some of its verbs that is not open: the other verbs go on
            if (LOGIN.contains(r.access)) return Auth.login(item, "");
            return Auth.unknown(item, r.access + "() in the security filter chain — verify what it checks");
        }
        return Auth.unknown(null, "no security filter chain rule matches this route — verify");
    }

    /** Ant-style match, as Spring does it: ** any path, * one segment, ? one character, {var} one segment. */
    static boolean matches(String pattern, String route) {
        boolean tail = pattern.endsWith("/**");           // "/api/**" matches "/api" too
        StringBuilder rx = new StringBuilder();
        String src = tail ? pattern.substring(0, pattern.length() - 3) : pattern;
        for (int i = 0; i < src.length(); i++) {
            char ch = src.charAt(i);
            if (ch == '*' && i + 1 < src.length() && src.charAt(i + 1) == '*') {
                rx.append(".*");
                i++;
            } else if (ch == '*') rx.append("[^/]*");
            else if (ch == '?') rx.append("[^/]");
            else if (ch == '{') {
                int end = src.indexOf('}', i);
                rx.append("[^/]+");
                i = end < 0 ? src.length() : end;
            } else rx.append(Pattern.quote(String.valueOf(ch)));
        }
        if (tail) rx.append("(/.*)?");
        return Pattern.matches(rx.toString(), route);
    }

    static String nodeText(Node n) {
        String s = n.toString().replaceAll("\\s+", " ");
        return s.length() > 160 ? s.substring(0, 157) + "..." : s;
    }
}
