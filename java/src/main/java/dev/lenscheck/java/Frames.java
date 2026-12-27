package dev.lenscheck.java;

import com.github.javaparser.ast.body.MethodDeclaration;
import com.github.javaparser.ast.body.TypeDeclaration;
import com.google.gson.JsonArray;
import com.google.gson.JsonObject;

/**
 * One method's frame for the shared walk: its facts (db, external, async, cache, pii, sql) and the repo methods it
 * calls. shortcut: facts and callees are not read yet (routes and auth come first); every frame is empty.
 */
final class Frames {
    /** The stable follow key of a method: its class's qualified name and its signature. */
    static String key(MethodDeclaration m) {
        TypeDeclaration<?> t = m.findAncestor(TypeDeclaration.class).orElse(null);
        String owner = t == null ? "?" : t.getFullyQualifiedName().orElse(t.getNameAsString());
        return owner + "#" + m.getSignature().asString();
    }

    static JsonObject frame(Index index, JsonObject config, String key) {
        JsonObject out = new JsonObject();
        out.add("facts", new JsonArray());
        out.add("callees", new JsonArray());
        out.add("notes", new JsonObject());
        return out;
    }
}
