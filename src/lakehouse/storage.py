"""Small file helpers that work on local disk and S3 through Spark's Hadoop filesystem."""

from pyspark.sql import SparkSession


class Storage:
    def __init__(self, spark: SparkSession):
        self._jvm = spark._jvm
        self._conf = spark._jsc.hadoopConfiguration()

    def _open(self, path: str):
        jpath = self._jvm.org.apache.hadoop.fs.Path(path)
        return jpath.getFileSystem(self._conf), jpath

    def exists(self, path: str) -> bool:
        fs, jpath = self._open(path)
        return fs.exists(jpath)

    def list_dirs(self, path: str) -> list[str]:
        fs, jpath = self._open(path)
        if not fs.exists(jpath):
            return []
        return sorted(s.getPath().getName() for s in fs.listStatus(jpath) if s.isDirectory())

    def read_text(self, path: str) -> str:
        fs, jpath = self._open(path)
        stream = fs.open(jpath)
        try:
            return self._jvm.org.apache.commons.io.IOUtils.toString(stream, "UTF-8")
        finally:
            stream.close()

    def write_text(self, path: str, text: str) -> None:
        fs, jpath = self._open(path)
        stream = fs.create(jpath, True)
        try:
            stream.write(bytearray(text, "utf-8"))
        finally:
            stream.close()

    def delete(self, path: str) -> None:
        fs, jpath = self._open(path)
        fs.delete(jpath, True)
