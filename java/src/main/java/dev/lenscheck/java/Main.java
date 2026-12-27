package dev.lenscheck.java;

import com.google.gson.Gson;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;

import java.io.BufferedReader;
import java.io.FileDescriptor;
import java.io.FileOutputStream;
import java.io.InputStreamReader;
import java.io.PrintStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;

/**
 * The frontend process: {@code java -jar lenscheck-java.jar <repo root> [config.json]}. Reads one JSON request per
 * line on stdin and writes one JSON response per line on stdout:
 * <pre>
 *   {"cmd": "roots"}            → {"roots": [{route, methods, handler, file, line, key, auth}], "skipped": [...]}
 *   {"cmd": "frame", "key": K}  → {"facts": [...], "callees": [{key, file}], "notes": {...}}
 * </pre>
 * A request that fails answers {"error": "..."}; the process keeps serving. stdout carries only the protocol.
 */
public final class Main {
    public static void main(String[] args) throws Exception {
        PrintStream out = new PrintStream(new FileOutputStream(FileDescriptor.out), true, StandardCharsets.UTF_8);
        System.setOut(System.err);          // a library that prints must not break the protocol
        if (args.length < 1) {
            System.err.println("usage: lenscheck-java <repo root> [config.json]");
            System.exit(2);
        }
        JsonObject config = args.length > 1
            ? JsonParser.parseString(Files.readString(Path.of(args[1]))).getAsJsonObject() : new JsonObject();
        Index index = Index.build(Path.of(args[0]));
        Gson gson = new Gson();
        BufferedReader in = new BufferedReader(new InputStreamReader(System.in, StandardCharsets.UTF_8));
        for (String line; (line = in.readLine()) != null; ) {
            if (line.isBlank()) continue;
            JsonObject resp;
            try {
                JsonObject req = JsonParser.parseString(line).getAsJsonObject();
                String cmd = req.get("cmd").getAsString();
                if (cmd.equals("quit")) return;
                resp = switch (cmd) {
                    case "roots" -> Routes.roots(index, config);
                    case "frame" -> Frames.frame(index, config, req.get("key").getAsString());
                    default -> error("unknown cmd " + cmd);
                };
            } catch (Exception | StackOverflowError e) {
                resp = error(e.toString());
            }
            out.println(gson.toJson(resp));
        }
    }

    static JsonObject error(String message) {
        JsonObject o = new JsonObject();
        o.addProperty("error", message);
        return o;
    }
}
