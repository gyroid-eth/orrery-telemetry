### Tests

- Reserve the isolated global HTTP fixture socket through child startup to avoid parallel-worker port reuse without weakening real HTTP assertions.
