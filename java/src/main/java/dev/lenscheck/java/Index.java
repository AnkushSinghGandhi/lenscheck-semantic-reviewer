package dev.lenscheck.java;

import com.github.javaparser.JavaParser;
import com.github.javaparser.ParseResult;
import com.github.javaparser.ParserConfiguration;
import com.github.javaparser.ast.CompilationUnit;
import com.github.javaparser.ast.Node;
import com.github.javaparser.ast.body.ClassOrInterfaceDeclaration;
import com.github.javaparser.ast.body.TypeDeclaration;
import com.github.javaparser.symbolsolver.JavaSymbolSolver;
import com.github.javaparser.symbolsolver.resolution.typesolvers.CombinedTypeSolver;
import com.github.javaparser.symbolsolver.resolution.typesolvers.JavaParserTypeSolver;
import com.github.javaparser.symbolsolver.resolution.typesolvers.ReflectionTypeSolver;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.stream.Stream;

/** Every main-source Java file of a repo, parsed once with symbol resolution, plus the lookups the adapters share. */
final class Index {
    private static final Set<String> SKIP_DIRS = Set.of(".git", "target", "build", "out", "node_modules", ".gradle",
        ".idea", "generated", "generated-sources");

    final Path root;
    final List<CompilationUnit> units = new ArrayList<>();
    final List<String> skipped = new ArrayList<>();                         // files that did not parse
    final Map<String, List<TypeDeclaration<?>>> types = new HashMap<>();    // simple name -> declarations
    private final Map<CompilationUnit, String> paths = new HashMap<>();

    private Index(Path root) {
        this.root = root;
    }

    static Index build(Path root) throws IOException {
        Index index = new Index(root.toAbsolutePath().normalize());
        List<Path> files;
        try (Stream<Path> walk = Files.walk(index.root)) {
            files = walk.filter(p -> p.toString().endsWith(".java") && Files.isRegularFile(p) && index.mainSource(p))
                .sorted().toList();
        }
        // one type solver per source root (the folder a file's package starts in), so calls resolve across files
        CombinedTypeSolver solver = new CombinedTypeSolver(new ReflectionTypeSolver());
        Set<Path> sourceRoots = new LinkedHashSet<>();
        JavaParser bare = new JavaParser(new ParserConfiguration().setLanguageLevel(ParserConfiguration.LanguageLevel.JAVA_21));
        for (Path f : files) {
            try {
                bare.parse(f).getResult().flatMap(CompilationUnit::getPackageDeclaration).ifPresentOrElse(
                    pd -> sourceRoots.add(sourceRoot(f, pd.getNameAsString())), () -> sourceRoots.add(f.getParent()));
            } catch (IOException ignored) {
                // read again below, where it is reported
            }
        }
        for (Path r : sourceRoots) {
            if (r != null && Files.isDirectory(r)) solver.add(new JavaParserTypeSolver(r));
        }
        JavaParser parser = new JavaParser(new ParserConfiguration()
            .setLanguageLevel(ParserConfiguration.LanguageLevel.JAVA_21)
            .setSymbolResolver(new JavaSymbolSolver(solver)));
        for (Path f : files) {
            String rel = index.root.relativize(f).toString().replace('\\', '/');
            try {
                ParseResult<CompilationUnit> res = parser.parse(f);
                if (res.getResult().isEmpty() || !res.isSuccessful()) {
                    index.skipped.add(rel);
                    if (res.getResult().isEmpty()) continue;
                }
                CompilationUnit cu = res.getResult().get();
                index.units.add(cu);
                index.paths.put(cu, rel);
                for (TypeDeclaration<?> t : cu.findAll(TypeDeclaration.class)) {
                    index.types.computeIfAbsent(t.getNameAsString(), k -> new ArrayList<>()).add(t);
                }
            } catch (IOException e) {
                index.skipped.add(rel);
            }
        }
        return index;
    }

    private boolean mainSource(Path p) {
        Path rel = root.relativize(p);
        for (int i = 0; i < rel.getNameCount() - 1; i++) {
            String part = rel.getName(i).toString();
            if (SKIP_DIRS.contains(part)) return false;
            if (part.equals("src") && i + 1 < rel.getNameCount() - 1 && rel.getName(i + 1).toString().equals("test")) return false;
        }
        return true;
    }

    private static Path sourceRoot(Path file, String pkg) {
        Path dir = file.getParent();
        for (int i = pkg.split("\\.").length; i > 0 && dir != null; i--) dir = dir.getParent();
        return dir;
    }

    /** Repo-relative path of the file a node is in. */
    String file(Node n) {
        return n.findCompilationUnit().map(paths::get).orElse("?");
    }

    static int line(Node n) {
        return n.getBegin().map(p -> p.line).orElse(0);
    }

    /** The class or interface declarations named so (simple name), in parse order. */
    List<ClassOrInterfaceDeclaration> classes(String simpleName) {
        List<ClassOrInterfaceDeclaration> out = new ArrayList<>();
        for (TypeDeclaration<?> t : types.getOrDefault(simpleName, List.of())) {
            if (t instanceof ClassOrInterfaceDeclaration c) out.add(c);
        }
        return out;
    }
}
