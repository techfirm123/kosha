package fixtures;

import java.util.List;

/**
 * Valid source used by the Java project analyzer integration test.
 */
public class InventoryService {
    public List<String> listInventory() {
        return List.of("keyboard", "mouse", "monitor");
    }
}