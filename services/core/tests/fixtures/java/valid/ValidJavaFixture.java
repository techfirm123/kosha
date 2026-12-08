package fixtures.valid;

import java.util.List;

/**
 * Representative Java source for Kosha's parser integration tests.
 */
public class ValidJavaFixture {
    private final List<String> values;

    public ValidJavaFixture(List<String> values) {
        this.values = values;
    }

    public int count() {
        return values.size();
    }
}