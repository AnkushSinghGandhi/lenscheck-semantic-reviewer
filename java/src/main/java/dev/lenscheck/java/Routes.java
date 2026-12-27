package dev.lenscheck.java;

import com.github.javaparser.ast.CompilationUnit;
import com.github.javaparser.ast.body.ClassOrInterfaceDeclaration;
import com.github.javaparser.ast.body.FieldDeclaration;
import com.github.javaparser.ast.body.MethodDeclaration;
import com.github.javaparser.ast.body.VariableDeclarator;
import com.github.javaparser.ast.expr.AnnotationExpr;
import com.github.javaparser.ast.expr.ArrayInitializerExpr;
import com.github.javaparser.ast.expr.BinaryExpr;
import com.github.javaparser.ast.expr.Expression;
import com.github.javaparser.ast.expr.FieldAccessExpr;
import com.github.javaparser.ast.expr.MemberValuePair;
import com.github.javaparser.ast.expr.NameExpr;
import com.github.javaparser.ast.expr.NormalAnnotationExpr;
import com.github.javaparser.ast.expr.SingleMemberAnnotationExpr;
import com.github.javaparser.ast.expr.StringLiteralExpr;
import com.github.javaparser.ast.nodeTypes.NodeWithAnnotations;
import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;

/** Spring MVC endpoints: controller classes × their mapped methods, each with who may call it. */
final class Routes {
    private static final Map<String, String> VERB_OF = Map.of("GetMapping", "GET", "PostMapping", "POST",
        "PutMapping", "PUT", "PatchMapping", "PATCH", "DeleteMapping", "DELETE");
    private static final Set<String> LOGIN_EXPR = Set.of("isAuthenticated", "isFullyAuthenticated", "hasRole",
        "hasAnyRole", "hasAuthority", "hasAnyAuthority", "denyAll", "isRememberMe", "principal", "authentication");

    static JsonObject roots(Index index, JsonObject config) {
        Map<String, String> cfg = authConfig(config);
        Security security = Security.read(index);
        JsonArray roots = new JsonArray();
        for (CompilationUnit cu : index.units) {
            for (ClassOrInterfaceDeclaration c : cu.findAll(ClassOrInterfaceDeclaration.class)) {
                if (!has(c, "RestController") && !has(c, "Controller")) continue;
                List<String> prefixes = c.getAnnotations().stream().filter(a -> simple(a).equals("RequestMapping"))
                    .findFirst().map(a -> paths(index, a)).orElse(List.of(""));
                Auth classAuth = annotationAuth(c, cfg);
                for (MethodDeclaration m : c.getMethods()) {
                    AnnotationExpr mapping = m.getAnnotations().stream()
                        .filter(a -> VERB_OF.containsKey(simple(a)) || simple(a).equals("RequestMapping"))
                        .findFirst().orElse(null);
                    if (mapping == null) continue;
                    List<String> verbs = verbs(mapping);
                    Auth methodAuth = annotationAuth(m, cfg);
                    for (String prefix : prefixes) {
                        for (String path : paths(index, mapping)) {
                            String route = join(prefix, path);
                            // method security replaces the class's; the filter chain applies on top of either
                            Auth auth = Auth.combine(methodAuth != null ? methodAuth : classAuth,
                                security.decide(route, verbs));
                            if (auth == null) auth = Auth.unknown(null, "no auth annotation or security filter chain found — verify");
                            JsonObject r = new JsonObject();
                            r.addProperty("route", route);
                            JsonArray vs = new JsonArray();
                            verbs.forEach(vs::add);
                            r.add("methods", vs);
                            r.addProperty("handler", c.getNameAsString() + "." + m.getNameAsString());
                            r.addProperty("file", index.file(m));
                            r.addProperty("line", Index.line(m));
                            r.addProperty("key", Frames.key(m));
                            r.add("auth", auth.json());
                            roots.add(r);
                        }
                    }
                }
            }
        }
        JsonObject out = new JsonObject();
        out.add("roots", roots);
        JsonArray skipped = new JsonArray();
        index.skipped.forEach(skipped::add);
        out.add("skipped", skipped);
        return out;
    }

    /** What the class's or method's own annotations say about who may call it, or null when none does. */
    static Auth annotationAuth(NodeWithAnnotations<?> n, Map<String, String> cfg) {
        List<Auth> said = new ArrayList<>();
        for (AnnotationExpr a : n.getAnnotations()) {
            String name = simple(a), item = Security.nodeText(a);
            String kind = cfg.get(name);
            if ("login".equals(kind)) {
                said.add(Auth.login(item + " (your config)", "login per your config: " + name));
            } else if ("app-key".equals(kind)) {
                said.add(Auth.appKey(item, "only an app key (" + name + "): a key the client carries is no login — verify who holds it"));
            } else if (name.equals("PreAuthorize")) {
                String expr = String.join("", a.findAll(StringLiteralExpr.class).stream().map(StringLiteralExpr::asString).toList());
                if (LOGIN_EXPR.stream().anyMatch(expr::contains)) said.add(Auth.login(item, ""));
                else if (expr.contains("permitAll") || expr.contains("isAnonymous")) said.add(Auth.open(item, "anyone can call it: " + item));
                else said.add(Auth.unknown(item, item + " — verify what it checks"));
            } else if (name.equals("Secured") || name.equals("RolesAllowed") || name.equals("DenyAll")) {
                said.add(Auth.login(item, ""));
            } else if (name.equals("PermitAll")) {
                said.add(Auth.open(item, "anyone can call it: @PermitAll"));
            }
        }
        return Auth.combine(said.toArray(Auth[]::new));
    }

    private static Map<String, String> authConfig(JsonObject config) {
        Map<String, String> out = new HashMap<>();
        if (config.has("auth") && config.get("auth").isJsonObject()) {
            for (Map.Entry<String, JsonElement> e : config.getAsJsonObject("auth").entrySet()) {
                out.put(e.getKey(), e.getValue().getAsString());
            }
        }
        return out;
    }

    private static boolean has(NodeWithAnnotations<?> n, String name) {
        return n.getAnnotations().stream().anyMatch(a -> simple(a).equals(name));
    }

    static String simple(AnnotationExpr a) {
        String n = a.getNameAsString();
        return n.substring(n.lastIndexOf('.') + 1);
    }

    /** The verbs a mapping annotation names; empty means any verb. */
    static List<String> verbs(AnnotationExpr a) {
        String v = VERB_OF.get(simple(a));
        if (v != null) return List.of(v);
        List<String> out = new ArrayList<>();
        if (a instanceof NormalAnnotationExpr n) {
            for (MemberValuePair p : n.getPairs()) {
                if (!p.getNameAsString().equals("method")) continue;
                p.getValue().walk(Expression.class, e -> {
                    if (e instanceof FieldAccessExpr f) out.add(f.getNameAsString());
                    else if (e instanceof NameExpr ne && !(e.getParentNode().orElse(null) instanceof FieldAccessExpr)) out.add(ne.getNameAsString());
                });
            }
        }
        return out;
    }

    /** The paths a mapping annotation names ("" when it names none). */
    static List<String> paths(Index index, AnnotationExpr a) {
        List<Expression> values = new ArrayList<>();
        if (a instanceof SingleMemberAnnotationExpr s) values.add(s.getMemberValue());
        if (a instanceof NormalAnnotationExpr n) {
            for (MemberValuePair p : n.getPairs()) {
                if (p.getNameAsString().equals("value") || p.getNameAsString().equals("path")) values.add(p.getValue());
            }
        }
        List<String> out = new ArrayList<>();
        for (Expression v : values) {
            if (v instanceof ArrayInitializerExpr arr) arr.getValues().forEach(e -> out.add(text(index, e)));
            else out.add(text(index, v));
        }
        return out.isEmpty() ? List.of("") : out;
    }

    /** A string expression's value: a literal, a + of parts, or a constant defined in the repo; "{?}" if unknown. */
    static String text(Index index, Expression e) {
        if (e instanceof StringLiteralExpr s) return s.asString();
        if (e instanceof BinaryExpr b && b.getOperator() == BinaryExpr.Operator.PLUS) return text(index, b.getLeft()) + text(index, b.getRight());
        String name = e instanceof NameExpr n ? n.getNameAsString() : e instanceof FieldAccessExpr f ? f.getNameAsString() : null;
        if (name != null) {
            for (CompilationUnit cu : index.units) {
                for (FieldDeclaration fd : cu.findAll(FieldDeclaration.class)) {
                    for (VariableDeclarator vd : fd.getVariables()) {
                        if (vd.getNameAsString().equals(name) && vd.getInitializer().isPresent()
                            && vd.getInitializer().get() instanceof StringLiteralExpr s) return s.asString();
                    }
                }
            }
        }
        return "{?}";
    }

    static String join(String prefix, String path) {
        String r = ("/" + prefix + "/" + path).replaceAll("/+", "/");
        return r.length() > 1 && r.endsWith("/") ? r.substring(0, r.length() - 1) : r;
    }
}
