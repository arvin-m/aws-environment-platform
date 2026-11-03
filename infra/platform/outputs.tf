output "results_queue_url" {
  description = "Queue that pipeline runs report to."
  value       = aws_sqs_queue.results.url
}

output "results_dlq_url" {
  description = "Results that could not be processed."
  value       = aws_sqs_queue.results_dlq.url
}
