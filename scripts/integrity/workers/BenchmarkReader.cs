// Compile separately with BackupHash.cs and /main:BenchmarkReader. The
// ordinary hash helper gains no new commands. B01 accepts only fixture names.
using System;
using System.IO;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;

public static partial class BackupHash {
    private static void Reply(Stream output, string message) {
        byte[] line = Encoding.ASCII.GetBytes(message + "\n");
        output.Write(line, 0, line.Length);
        output.Flush();
    }

    public static void BenchmarkRead() {
        Stream output = Console.OpenStandardOutput();
        byte[] buffer = new byte[262144];
        string request;
        // Console.ReadLine can outlive a disconnected Windows SSH session.
        // A blocked read must self-terminate even if QUIT never arrives.
        using (var idle = new Timer(_ => Environment.Exit(124), null, -1, -1))
        while (true) {
            idle.Change(600000, -1);
            request = Console.ReadLine();
            idle.Change(-1, -1);
            if (request == null) return;
            if (request == "QUIT") {
                Reply(output, "BYE");
                return;
            }
            if (!Regex.IsMatch(request, @"\A[MD] (small|medium|large|oversized)/[0-9]{4}\.bin\z"))
                throw new InvalidDataException();
            string path = @"D:\test-backup-data\benchmark\" + request.Substring(2).Replace('/', '\\');
            // Reopen for every check. No metadata is cached between operations.
            using (FileStream file = Open(path)) {
                if (request[0] == 'M') {
                    Reply(output, "M " + Stamp(file));
                } else {
                    long remaining = file.Length;
                    Reply(output, "D " + remaining);
                    while (remaining > 0) {
                        int count = file.Read(buffer, 0, (int)Math.Min(buffer.Length, remaining));
                        if (count <= 0) throw new EndOfStreamException();
                        output.Write(buffer, 0, count);
                        remaining -= count;
                    }
                    Reply(output, "END");
                }
            }
        }
    }
}

public static class BenchmarkReader {
    public static int Main() {
        try {
            using (var timer = new Timer(_ => Environment.Exit(124), null, 7200000, -1))
                BackupHash.BenchmarkRead();
            return 0;
        } catch (Exception) { return 1; }
    }
}
