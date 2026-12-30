//! Kernel TCP, native RDMA and rsocket endpoints for echo, HTTP/1.1 and gRPC benchmarks.

pub use bench_common::grpc::greeter;

pub mod common;
pub mod echo;
pub mod grpc;
pub mod h1;
pub mod streams;
pub mod tls_common;
